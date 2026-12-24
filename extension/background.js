"use strict";
// Answers requests from the native host (src/thunderbird_mcp/host.py).
// Commands: ping, find, trash. Moving to Trash is the only write, and the manifest
// deliberately leaves out "messagesDelete", so permanent deletion is impossible here.

const HOST = "thunderbird_mcp";
const SKIP_FOLDERS = ["trash", "drafts", "templates", "outbox", "sent"];
let port = null;
let retryMs = 1000;

const bareId = (s) => (s || "").replace(/^<|>$/g, "");

function addressOf(author) {
  const m = /<([^<>]+)>\s*$/.exec(author || "");
  return (m ? m[1] : author || "").trim().toLowerCase();
}

const isGmailFolder = (f) => /^\/\[(Gmail|Google Mail)\]/i.test(f.path || "");

async function matchingAccounts(filter) {
  const accounts = await browser.accounts.list(false);
  if (!filter) return accounts;
  const want = filter.toLowerCase();
  return accounts.filter((a) =>
    [a.name, ...(a.identities || []).map((i) => i.email)].some((s) => (s || "").toLowerCase().includes(want))
  );
}

async function accountFolders(accountId) {
  const folders = await browser.folders.query({ accountId });
  return folders.filter((f) => !f.isRoot && !f.isVirtual && !f.isUnified && !f.isTag);
}

function trashFolderOf(folders) {
  const trash = folders.filter((f) => (f.specialUse || []).includes("trash"));
  trash.sort((a, b) => a.path.split("/").length - b.path.split("/").length);
  return trash[0] || null;
}

function skipped(folder, trash) {
  if ((folder.specialUse || []).some((u) => SKIP_FOLDERS.includes(u))) return true;
  return !!trash && folder.path.startsWith(trash.path + "/");
}

async function* queryAll(info) {
  let page = await browser.messages.query(info);
  while (page) {
    yield* page.messages;
    page = page.id ? await browser.messages.continueList(page.id) : null;
  }
}

// Gmail shows one message in several folders (Inbox, All Mail, labels). Moving one copy to
// Trash removes them all on the server, so keep a single copy, preferring the Inbox.
function dedupeGmail(items) {
  const rank = (i) => (i.use.includes("inbox") ? 0 : i.use.includes("archives") ? 2 : 1);
  const best = new Map();
  for (const item of items) {
    const key = item.headerMessageId || `id:${item.id}`;
    const cur = best.get(key);
    if (!cur || rank(item) < rank(cur)) best.set(key, item);
  }
  return [...best.values()];
}

async function find({ senders, account, since, before, limit }) {
  if (!Array.isArray(senders) || !senders.length) throw new Error("find needs at least one sender address");
  const wanted = new Set(senders.map((s) => s.trim().toLowerCase()));
  const accounts = await matchingAccounts(account);
  if (!accounts.length) throw new Error(`No Thunderbird account matches "${account}"`);

  const all = [];
  for (const acct of accounts) {
    const folders = await accountFolders(acct.id);
    const trash = trashFolderOf(folders);
    const searched = folders.filter((f) => !skipped(f, trash));
    if (!searched.length) continue;
    const byId = new Map(searched.map((f) => [f.id, f]));
    let items = [];
    for (const author of wanted) {
      const info = { folderId: searched.map((f) => f.id), author };
      if (since) info.fromDate = new Date(`${since}T00:00:00`);
      if (before) info.toDate = new Date(`${before}T00:00:00`);
      for await (const m of queryAll(info)) {
        if (!wanted.has(addressOf(m.author))) continue;
        const folder = byId.get(m.folder.id) || m.folder;
        items.push({
          id: m.id,
          headerMessageId: bareId(m.headerMessageId),
          date: new Date(m.date).toISOString(),
          from: m.author,
          address: addressOf(m.author),
          subject: m.subject,
          account: acct.name,
          folder: folder.path,
          use: folder.specialUse || [],
        });
      }
    }
    if (folders.some(isGmailFolder)) items = dedupeGmail(items);
    all.push(...items);
  }
  all.sort((a, b) => b.date.localeCompare(a.date));
  const max = limit || 500;
  return {
    total: all.length,
    messages: all.slice(0, max).map(({ use, ...rest }) => rest),
  };
}

async function trash({ messages }) {
  if (!Array.isArray(messages) || !messages.length) throw new Error("trash needs a list of messages");
  const failed = [];
  const groups = new Map(); // source folder id -> { accountId, items }
  for (const want of messages) {
    try {
      // Numeric ids are reused after a restart, so check this is still the previewed message.
      const m = await browser.messages.get(want.id);
      if (bareId(m.headerMessageId) !== want.headerMessageId || addressOf(m.author) !== want.address) {
        throw new Error("message changed since the preview");
      }
      const g = groups.get(m.folder.id) || { accountId: m.folder.accountId, items: [] };
      g.items.push(want);
      groups.set(m.folder.id, g);
    } catch (e) {
      failed.push({ ...want, error: String(e.message || e) });
    }
  }
  const moved = [];
  for (const { accountId, items } of groups.values()) {
    try {
      const target = trashFolderOf(await accountFolders(accountId));
      if (!target) throw new Error("this account has no Trash folder");
      await browser.messages.move(items.map((i) => i.id), target.id);
      moved.push(...items.map((i) => ({ ...i, trash: target.path })));
    } catch (e) {
      failed.push(...items.map((i) => ({ ...i, error: String(e.message || e) })));
    }
  }
  return { moved, failed };
}

async function ping() {
  const accounts = await browser.accounts.list(false);
  return { version: browser.runtime.getManifest().version, accounts: accounts.map((a) => a.name) };
}

const COMMANDS = { ping, find, trash };

async function onRequest(p, { id, cmd, args }) {
  try {
    if (!Object.hasOwn(COMMANDS, cmd)) throw new Error(`Unknown command ${cmd}`);
    p.postMessage({ id, ok: true, result: await COMMANDS[cmd](args || {}) });
  } catch (e) {
    p.postMessage({ id, ok: false, error: String(e.message || e) });
  }
}

function connect() {
  const p = (port = browser.runtime.connectNative(HOST));
  const openedAt = Date.now();
  p.onMessage.addListener((msg) => onRequest(p, msg));
  p.onDisconnect.addListener(() => {
    console.warn("thunderbird-mcp host disconnected", p.error && p.error.message);
    if (port !== p) return;
    port = null;
    retryMs = Date.now() - openedAt > 60000 ? 1000 : Math.min(retryMs * 2, 60000);
    setTimeout(connect, retryMs);
  });
}

if (typeof module === "undefined") connect();
else module.exports = { find, trash, ping, addressOf };
