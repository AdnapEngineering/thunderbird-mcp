// Minimal stand-in for Thunderbird: launches host.py, speaks native messaging, runs background.js.
const { spawn } = require("child_process");
const F = (id, accountId, path, specialUse = []) => ({ id, accountId, path, specialUse });
const folders = [
  F("y-inbox", "y", "/Inbox", ["inbox"]), F("y-trash", "y", "/Trash", ["trash"]), F("y-oldtrash", "y", "/Trash/old"),
  F("g-inbox", "g", "/INBOX", ["inbox"]), F("g-all", "g", "/[Gmail]/All Mail", ["archives"]),
  F("g-trash", "g", "/[Gmail]/Trash", ["trash"]),
];
const M = (id, f, author, subject, day, mid) => ({
  id, author, subject, date: new Date(`2026-12-${day}T00:00:00Z`), headerMessageId: mid || `m${id}@x`,
  folder: folders.find((x) => x.id === f),
});
const msgs = [
  M(1, "y-inbox", "Shop <news@shop.com>", "sale 1", "01"), M(2, "y-inbox", "Shop <news@shop.com>", "sale 2", "03"),
  M(3, "y-inbox", "Shop <orders@shop.com>", "order", "02"), M(4, "y-trash", "news@shop.com", "old", "01"),
  M(10, "g-inbox", "news@shop.com", "g", "01", "same@x"), M(11, "g-all", "news@shop.com", "g", "01", "same@x"),
];
const addr = (a) => (/<(.+)>/.exec(a) || [0, a])[1].toLowerCase();
let pages = {};
global.browser = {
  runtime: { getManifest: () => ({ version: "test" }) },
  accounts: { list: async () => [{ id: "y", name: "me@yahoo.com", identities: [] }, { id: "g", name: "me@gmail.com", identities: [] }] },
  folders: { query: async (q) => folders.filter((f) => f.accountId === q.accountId) },
  messages: {
    query: async (q) => {
      const hit = msgs.filter((m) => q.folderId.includes(m.folder.id) && addr(m.author) === q.author &&
        (!q.fromDate || m.date > q.fromDate) && (!q.toDate || m.date < q.toDate));
      pages.p = hit.slice(1); // one per page, to exercise continueList
      return { id: hit.length > 1 ? "p" : null, messages: hit.slice(0, 1) };
    },
    continueList: async () => ({ id: null, messages: pages.p }),
    get: async (id) => msgs.find((m) => m.id === id),
    move: async (ids, dest) => { for (const m of msgs) if (ids.includes(m.id)) m.folder = folders.find((f) => f.id === dest); },
  },
};
const api = require("../extension/background.js");
const cmds = {
  ping: api.ping, find: api.find, trash: api.trash,
  state: async () => Object.fromEntries(msgs.map((m) => [m.id, m.folder.id])),
  swap: async ({ id }) => { msgs.find((m) => m.id === id).headerMessageId = "other@x"; },
};
const host = spawn(process.argv[2], ["manifest.json", "addon-id"], { stdio: ["pipe", "pipe", "inherit"] });
let buf = Buffer.alloc(0);
host.stdout.on("data", async (d) => {
  buf = Buffer.concat([buf, d]);
  while (buf.length >= 4 && buf.length >= 4 + buf.readUInt32LE(0)) {
    const n = buf.readUInt32LE(0), { id, cmd, args } = JSON.parse(buf.subarray(4, 4 + n));
    buf = buf.subarray(4 + n);
    let out;
    try { out = { id, ok: true, result: (await cmds[cmd](args)) ?? null }; } catch (e) { out = { id, ok: false, error: e.message }; }
    const b = Buffer.from(JSON.stringify(out)), h = Buffer.alloc(4);
    h.writeUInt32LE(b.length); host.stdin.write(Buffer.concat([h, b]));
  }
});
process.stdin.on("end", () => { host.stdin.end(); host.on("exit", () => process.exit(0)); }).resume();
