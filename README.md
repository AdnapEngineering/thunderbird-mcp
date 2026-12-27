# Thunderbird MCP

Lets an AI assistant such as Claude search and read the mail Thunderbird keeps on your computer, and clear out senders you no longer want. It needs no mail password, works while Thunderbird is closed, and can't send mail or delete it permanently.

**Try asking:**

```text
Find the invoice for my dishwasher and save the PDF.
What did the recruiter say after my last reply? Show me the whole conversation.
Which interview emails haven't I read yet?
Clear out everything from this shop, and show me how to unsubscribe.
```

## What it does

- **Searches every account at once** by sender, recipient, subject, date, folder or text in the message.
- **Shows whole conversations**, including your own replies, by following the reply headers. It never guesses by subject.
- **Knows your tags, stars and unread mail**, asked live from Thunderbird.
- **Clears out senders in two steps.** You see exactly what would go, and only those messages move to Trash. The same preview shows how to unsubscribe.
- **Says when an answer is incomplete.** If a search stopped early or something couldn't be checked, the result says so and how to go on.

| Tool | What it does | Needs Thunderbird open |
| :--- | :--- | :--- |
| `list_accounts` | Accounts and their folders | No |
| `search_messages` | Search, newest first | Only to filter by tag or star, and to show live state |
| `get_message` | One message as text, with its list of attachments | No |
| `get_thread` | The conversation around a message | Only to show live state |
| `save_attachment` | Saves an attachment to one fixed folder | No |
| `get_unsubscribe_links` | How to unsubscribe from a sender. It never opens the link | No |
| `preview_trash` | What would be cleared out. Changes nothing | Yes |
| `trash_messages` | Moves the previewed messages to Trash | Yes |

## How it works

```
             ┌── reads ──▶ Thunderbird's mail files on disk
AI assistant │
     │       │
     └─▶ MCP server
             │
             └── private socket ──▶ add-on in Thunderbird ──▶ live tags and read state, move to Trash
```

Reading uses the copy of your mail that Thunderbird already keeps on disk. The server never writes to those files. It keeps a small index of senders, recipients, subjects and dates so searches are quick, but no message text.

The local copy can't show tags, and its read state is often out of date. It also can't move mail. Those go through a small Thunderbird add-on, so Thunderbird makes the change and syncs it as if you had done it yourself.

**Built with** Python, the MCP Python SDK, SQLite and a Thunderbird WebExtension. More than 140 tests run the real server and add-on code against a made-up mailbox and a stand-in for Thunderbird.

## Safety

Anyone can send you an email, and an email can contain text written to trick an AI. So I kept what the tools can do small, whatever the assistant is told:

- **No sending and no permanent delete.** There is no tool for either, and the add-on doesn't have Thunderbird's permission to delete.
- **Only previewed messages can be trashed**, once, within 15 minutes. Each one is checked again before it moves. The preview is for you to look at, but the server can't tell whether you did.
- **Emails are marked as untrusted text**, and text you couldn't see in the message, such as hidden HTML, is left out. This lowers the risk but doesn't remove it. Some tricks still get through, such as text hidden by a stylesheet or made transparent.
- **Attachments go to one folder** and never replace a file. An email can't choose where they go.
- **No network port.** The server and the add-on talk through a private file only your user can open.

What the assistant reads is sent to the AI service behind it, as with anything else you show it.

## Set it up

You need Linux, [uv](https://docs.astral.sh/uv/getting-started/installation/) and Thunderbird 140 or later. Reading works with any Thunderbird install, but the add-on doesn't work with the Flatpak or Snap versions.

1. Get the code and connect it to Claude Code. Use the full path to the folder:

   ```sh
   cd /path/to/thunderbird-mcp && uv sync
   claude mcp add --scope user thunderbird -- uv run --directory /path/to/thunderbird-mcp thunderbird-mcp
   ```

   You can now search and read mail.

2. For tags, read state and clearing out senders, build the add-on:

   ```sh
   uv run thunderbird-mcp install-addon
   ```

   Then in Thunderbird, open Add-ons Manager > gear menu > Install Add-on From File, and pick the `.xpi` file from the `dist` folder.

[Setup](docs/setup.md) covers moving from the Flatpak, updating, settings and common problems.

## Why this one

There are about 50 Thunderbird MCP servers on GitHub, and several do far more than this. I made this one do less, more carefully:

| | This project | The three most popular |
| :--- | :--- | :--- |
| Reads mail while Thunderbird is closed | Yes | No |
| Clearing out mail | Only what was previewed | No preview needed |
| Permanent delete | Not possible | Possible |
| Network port on your computer | None | One or more |

**Pick another one** if you want to write mail, manage a calendar or contacts, search inside PDFs, or use Windows. [The comparison](docs/comparison.md) names the best fit for each.

## Limits

- It has only been used on one computer, with Linux and Thunderbird 153 ESR. The live tags and read state have only been tested against a stand-in so far.
- It finds only mail that Thunderbird has downloaded for offline use, in its default mbox storage.
- Searching inside message text is thorough but slow. Each search reads for up to 20 seconds, newest first, so going through a large mailbox takes several rounds. Searching by sender, subject or date is quick.
- Mail deleted on another device can still show up until Thunderbird tidies its files.

## Development

```sh
uv run python -m unittest discover tests   # needs Node
```

Tests use a made-up profile and never touch your mail. If you change the index (`~/.cache/thunderbird-mcp/index.sqlite`), add columns but don't rename or remove any, because other scripts read its `msgs` table.

## License

[MIT](LICENSE)
