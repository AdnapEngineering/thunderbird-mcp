# How it compares

Checked on 2026-12-24. I read the relevant code of the three most popular servers. For the other three I only read the documentation. I didn't run any of them, and they change quickly, so check their pages for the current state.

| Project | Stars | What it's best at |
| :--- | :--- | :--- |
| [TKasperczyk/thunderbird-mcp](https://github.com/TKasperczyk/thunderbird-mcp) | 533 | The most features: mail, drafts, filters, calendar and contacts |
| [vitalio-sh/thunderbird-cli](https://github.com/vitalio-sh/thunderbird-cli) | 85 | A command line as well as an MCP server |
| [commonpost/thunderbird-mcp](https://github.com/commonpost/thunderbird-mcp) | 26 | Much like the first, for Windows, macOS and Linux, with more safety settings |
| [wadejbeckett/mcp-for-thunderbird](https://github.com/wadejbeckett/mcp-for-thunderbird) | 10 | Careful by default, with an installer and a settings page |
| [simonjamescarroll/thunderbirdmcp](https://github.com/simonjamescarroll/thunderbirdmcp) | 2 | Searching by meaning and inside PDF and Office files, and undoing moves |
| [DanielGP121/thunderbird-local-mcp](https://github.com/DanielGP121/thunderbird-local-mcp) | 1 | Fast full-text search, and it can't change your mailbox at all |

## The main differences

| | This project | TKasperczyk | vitalio-sh | commonpost | wadejbeckett |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Reads mail with Thunderbird closed | Yes | No | No | No | No |
| Before mail goes to Trash | Always a preview | Nothing | Nothing | Can ask you first, off by default | Not checked |
| Permanent delete | No | Yes | Yes | Yes | No |
| Sending | No | Yes, reviewed by default | Off by default | Yes, reviewed by default | Off by default |
| Drafts | No | Yes | Yes | Yes | Yes |
| How the parts talk | Private socket | Local web server | Local web server | Local web server | Local port with a key |
| Add-on access | 5 permissions | Full access | 16 permissions | Full access | 11 permissions |
| Size of the add-on's main file | About 270 lines | About 18,000 | About 1,200 | About 22,000 | Not checked |

"Full access" means the add-on uses a Thunderbird Experiment, which Thunderbird describes as "full, unrestricted access to Thunderbird and your computer". Reading filters and calendars needs it, so it's a trade for more features and not a flaw.

The last two projects in the first table read Thunderbird's files, as this one does, so they also work while it's closed. `simonjamescarroll` comes closest to this one: it also previews before it trashes mail, and it can undo the move. But it changes mail through your mail server, so it needs your account's password, and it can delete permanently. `DanielGP121` keeps the text of your mail in its index. This project doesn't, which is why its searches inside message text are slower.

## Reasons to use this one

- **You want to search your mail and clear it out without giving out a password.** It reads the files Thunderbird already has, and Thunderbird itself moves the mail.
- **You want the worst case to be small.** If an email tricks the assistant, it still can't send anything or delete anything for good.
- **You want to know when an answer is incomplete.** Searches say when they stopped early, and results say when tags or read state are missing.
- **You want to read the code before trusting it with your mail.** It's about 2,000 lines, tests not included.

## Reasons to use another

- **Writing mail, or working with your calendar, contacts or filters:** TKasperczyk or commonpost.
- **Finding text inside attachments, or searching by meaning:** simonjamescarroll.
- **Fast searches inside message text:** DanielGP121.
- **Windows or macOS:** commonpost.
- **A simple install with a settings page:** wadejbeckett.
- **Something other people have tested:** any with more users than this one. This project has only been used on one computer.

## What I took from them

Hidden-text removal, incomplete-result warnings, live tags, unsubscribe links and conversations all came from comparing this project with the first three. The ideas are theirs, and the code here is separate.
