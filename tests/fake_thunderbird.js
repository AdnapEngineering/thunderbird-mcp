// Minimal stand-in for Thunderbird: launches host.py, speaks native messaging, runs background.js.
// The messages API follows the source of Thunderbird 153 (ExtensionMessages.sys.mjs and schemas/messages.json).
const { spawn } = require("child_process");
const { permissions } = require("../extension/manifest.json");
const F = (id, accountId, path, specialUse = []) => ({ id, accountId, path, specialUse });
const folders = [
  F("y-inbox", "y", "/Inbox", ["inbox"]), F("y-trash", "y", "/Trash", ["trash"]), F("y-oldtrash", "y", "/Trash/old"),
  F("g-inbox", "g", "/INBOX", ["inbox"]), F("g-all", "g", "/[Gmail]/All Mail", ["archives"]),
  F("g-trash", "g", "/[Gmail]/Trash", ["trash"]),
  // Mail here must never be cleared out, even from a sender the user asked for.
  ...["sent", "drafts", "templates", "outbox"].map((use) => F(`y-${use}`, "y", `/${use}`, [use])),
  { ...F("y-search", "y", "/Saved search"), isVirtual: true },
];
const M = (id, f, author, subject, day, mid) => ({
  id, author, subject, date: new Date(`2026-12-${day}T00:00:00Z`), headerMessageId: mid || `m${id}@x`,
  folder: folders.find((x) => x.id === f), read: false, flagged: false, tags: [],
});
const msgs = [
  M(1, "y-inbox", "Shop <news@shop.com>", "sale 1", "01"), M(2, "y-inbox", "Shop <news@shop.com>", "sale 2", "03"),
  M(3, "y-inbox", "Shop <orders@shop.com>", "order", "02"), M(4, "y-trash", "news@shop.com", "old", "01"),
  M(10, "g-inbox", "news@shop.com", "g", "01", "same@x"), M(11, "g-all", "news@shop.com", "g", "01", "same@x"),
  M(5, "y-inbox", "Other <fakenews@shop.com>", "not the sender", "04"),
  ...["sent", "drafts", "templates", "outbox", "oldtrash", "search"].map((f, i) =>
    M(20 + i, `y-${f}`, "Shop <news@shop.com>", `in ${f}`, "05")),
];
// A message holds the key of a tag; people see the name.
const tags = [{ key: "$label1", tag: "Interview" }, { key: "jobalert", tag: "Job alert" }]
  .map((t) => ({ ...t, color: "#000080", ordinal: "" }));
const QUERY = ["folderId", "accountId", "author", "headerMessageId", "unread", "flagged", "tags", "fromDate", "toDate",
  "messagesPerPage"];
const lists = new Map();
let lastList = 0;
const list = (x) => (Array.isArray(x) ? x : [x]);

function matches(m, q) {
  const required = Object.keys(q.tags?.tags || {}).filter((k) => q.tags.tags[k]);
  // A part of the author is enough, as in Thunderbird.
  return (!q.author || m.author.toLowerCase().includes(q.author.toLowerCase())) &&
    (!q.headerMessageId || m.headerMessageId === q.headerMessageId) && // no angle brackets on either side
    (q.unread === undefined || m.read === !q.unread) && (q.flagged === undefined || m.flagged === q.flagged) &&
    (!required.length || required[q.tags.mode === "any" ? "some" : "every"]((k) => m.tags.includes(k))) &&
    (!q.fromDate || m.date >= q.fromDate) && (!q.toDate || m.date <= q.toDate); // both ends included
}

// A page can hold fewer messages than asked for, and the last one can be empty: Thunderbird sends what it has
// after a second. One message per page exercises that. A finished list is forgotten.
function nextPage(id) {
  if (!lists.has(id)) throw new Error(`No message list for id ${id}. Have you reached the end of a list?`);
  const messages = lists.get(id).splice(0, 1).map((m) => ({ ...m, tags: [...m.tags] }));
  if (messages.length) return { id, messages };
  lists.delete(id);
  return { id: null, messages };
}

global.browser = {
  runtime: { getManifest: () => ({ version: "test" }) },
  accounts: { list: async () => [{ id: "y", name: "me@yahoo.com", identities: [] }, { id: "g", name: "me@gmail.com", identities: [] }] },
  folders: { query: async (q) => folders.filter((f) => f.accountId === q.accountId) },
  messages: {
    query: async (q) => {
      const unknown = Object.keys(q).filter((k) => !QUERY.includes(k));
      if (unknown.length) throw new Error(`Unexpected property "${unknown[0]}"`);
      const inAccount = (f) => !q.accountId || list(q.accountId).includes(f.accountId);
      const searched = q.folderId ? list(q.folderId).map((id) => folders.find((f) => f.id === id)) : folders;
      // Folder by folder, in the order stored: not by date.
      const hits = searched.filter(inAccount).flatMap((f) => msgs.filter((m) => m.folder === f && matches(m, q)));
      const id = `list${++lastList}`;
      lists.set(id, hits);
      return nextPage(id);
    },
    continueList: async (id) => nextPage(id),
    ...(permissions.includes("messagesTagsList") && { tags: { list: async () => tags } }),
    get: async (id) => msgs.find((m) => m.id === id),
    move: async (ids, dest) => { for (const m of msgs) if (ids.includes(m.id)) m.folder = folders.find((f) => f.id === dest); },
  },
};
const api = require("../extension/background.js");
if (process.env.FAKE_OLD_ADDON) for (const cmd of ["status", "select"]) delete api.COMMANDS[cmd];
const cmds = { // for the tests only
  add: async ({ folder, date, mid, ...state }) => {
    msgs.push({ ...M(msgs.length + 100, folder, "a@b.c", "s", "01", mid), date: new Date(date), ...state });
  },
  sleep: ({ ms }) => new Promise((done) => setTimeout(done, ms)),
  state: async () => Object.fromEntries(msgs.map((m) => [m.id, m.folder.id])),
  swap: async ({ id, ...now }) => { Object.assign(msgs.find((m) => m.id === id), now); },
};
const send = (msg) => {
  const b = Buffer.from(JSON.stringify(msg)), h = Buffer.alloc(4);
  h.writeUInt32LE(b.length); host.stdin.write(Buffer.concat([h, b]));
};
const host = spawn(process.argv[2], ["manifest.json", "addon-id"], { stdio: ["pipe", "pipe", "inherit"] });
let buf = Buffer.alloc(0);
host.stdout.on("data", async (d) => {
  buf = Buffer.concat([buf, d]);
  while (buf.length >= 4 && buf.length >= 4 + buf.readUInt32LE(0)) {
    const n = buf.readUInt32LE(0), { id, cmd, args } = JSON.parse(buf.subarray(4, 4 + n));
    buf = buf.subarray(4 + n);
    if (Object.hasOwn(cmds, cmd)) cmds[cmd](args).then((result) => send({ id, ok: true, result: result ?? null }));
    else api.onRequest({ postMessage: send }, { id, cmd, args });
  }
});
process.stdin.on("end", () => { host.stdin.end(); host.on("exit", () => process.exit(0)); }).resume();
