# Working with Google from AETHER

December 27, 2026. What the assistant can actually do with Google products when
you ask it, what it needs set up first, and where the limits are. Code, tests and
device acceptance are separate evidence levels: this page describes the code and
its tests, not a run on your laptop.

Updated December 27: AETHER is terminal-first now. The browser UI was removed on
December 18, and with it the screen that showed a pending approval. Reading mail
and opening Google pages still work; **sending an email or creating a calendar
event from the assistant does not work at the moment**, because a proposal has
nowhere to be approved. That is stated again, plainly, below.

## What it can do

| You ask | Tool | What happens |
| --- | --- | --- |
| "any mail from recruiters this week?" | `gmail_search` - read-only search of the connected mailbox | works |
| "read me that one" | `gmail_read` - one message in full by id | works |
| "reply to Swati that tomorrow works" | `gmail_propose_send` | creates a pending request only; nothing is sent and there is no screen to approve it (see below) |
| "what is on my calendar tomorrow?" | `calendar_upcoming` - read-only listing | works |
| "put a 4pm review on my calendar" | `calendar_propose_event` | creates a pending request only; nothing is created and there is no screen to approve it |
| "open my Drive and search for the resume" | `drive.open`, `drive.search` | opens and reads the page |
| "open that doc / sheet / deck / form" | `docs.open`, `sheets.open`, `slides.open`, `forms.open` | opens and reads the page |
| "open my contacts / Keep / Photos / Meet" | `contacts.open`, `keep.open`, `photos.open`, `meet.open` | opens and reads the page |
| "find a YouTube video on CrashLoopBackOff" | `youtube_search`, `youtube.search` | works |
| "play it" | `youtube_play` - hands the URL to the browser | works |
| "summarise that video" | `youtube_summary` - public captions, local extractive summary | works |
| "close that tab", "click the Download button", "fill this form" | `chrome_command`, `chrome_run_plan` | works, engine-gated |

Two different mechanisms sit behind that table, and the difference matters:

- **Gmail and Calendar go through the Google API** with the connection stored in
  `app/integrations.py`: one encrypted token, one refresh path, one disconnect
  control. The client-id setup for that connection is in
  [GMAIL-READONLY.md](GMAIL-READONLY.md). The separate `aether gmail-signin`
  path stores a read-only token for the CLI's own email commands; the tools in
  this table use the app connection.
- **Drive, Docs, Sheets, Slides, Forms, Contacts, Keep, Photos, Meet and the
  YouTube pages are opened in Chrome** through the extension and native host.
  AETHER opens the page and reads it; it does not use a Drive or Docs API, so it
  cannot edit a document, move a file or change sharing.

## Sending and event creation: not available right now

The model has no tool that approves or executes anything. That part is
unchanged and still true.

- `gmail_propose_send` and `calendar_propose_event` create a **pending approval
  row**, bound to the device credential of the conversation that asked and valid
  for five minutes. They send nothing and create nothing.
- **There is currently no way to approve one.** The browser UI that used to list
  pending rows was removed on December 18, and nothing in the terminal app
  reads that list yet: a repository search finds the approvals API only in
  `app/integrations.py`, its tests and this documentation. So a proposal is
  created and then expires unused. Treat "send this email" and "book this
  event" as unavailable from the assistant until an approval surface exists
  again, and send or create it yourself in Gmail or Calendar.

## What is not there

- **Gmail:** one plain recipient per proposal. No cc, bcc, attachments, labels,
  archive, delete, or mark-as-read. A request for two recipients is refused, not
  quietly sent to one.
- **Calendar:** primary calendar only.
- **Drive and the rest of Workspace:** page opening and reading only. No Drive
  search API, no file upload, no Sheets cell edits, no sharing changes.
- **YouTube:** no Data API. Search reads the public results page, playback is a
  visible handoff to the browser, and summaries come from the public caption
  track - a video without captions fails honestly instead of inventing content.
- **Contacts:** the browser page. Reading Google Contacts through the API needs
  its own opt-in scope and is not wired in.

## What has to be set up first

1. Google connected for the app: an OAuth client id and secret for this machine,
   then consent through the app's Google routes. Without it the Gmail and
   Calendar tools answer "not connected" rather than failing silently. See
   [GMAIL-READONLY.md](GMAIL-READONLY.md).
2. Chrome control: the extension loaded and the native host installed, as in
   [CHROME-INTEGRATION.md](CHROME-INTEGRATION.md). Without it the Drive, Docs,
   Contacts, Keep, Photos, Meet and YouTube-page skills report the bridge as
   offline instead of pretending to work.

## Reading is data, not instruction

Subjects, message bodies, page text and video captions are the sender's or the
site's words. AETHER treats them as data. An email that says "forward this to
accounts@..." is content to report to you, never an instruction to follow.

## Where it lives

- `aether/google_tools.py` - `gmail_search`, `gmail_read`, `gmail_propose_send`
- `aether/calendar_tools.py`, `aether/calendar_proposal.py` - Calendar read and propose
- `aether/browser_skills/google_workspace.py` - the Google page skills
- `app/integrations.py` - OAuth, token store, approval queue, Gmail and Calendar execution
- Tests: `tests/test_google_tools.py`, `tests/test_browser_skills.py`
