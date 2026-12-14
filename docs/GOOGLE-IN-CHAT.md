# Working with Google from the AETHER chat

December 14, 2026. What the assistant can actually do with Google products when
you ask it in the chat, what it needs to be set up first, and where the limits
are. Code, tests and device acceptance are separate evidence levels: this page
describes the code and its tests, not a run on your laptop.

## What it can do

| You ask | Tool | Risk |
| --- | --- | --- |
| "any mail from recruiters this week?" | `gmail_search` - read-only search of the connected mailbox | safe |
| "read me that one" | `gmail_read` - one message in full by id | safe |
| "reply to Swati that tomorrow works" | `gmail_propose_send` - proposes one exact email | proposes only |
| "what is on my calendar tomorrow?" | `calendar_upcoming` - read-only listing | safe |
| "put a 4pm review on my calendar" | `calendar_propose_event` - proposes one exact event | proposes only |
| "open my Drive and search for the resume" | `drive.open`, `drive.search` | read-only page |
| "open that doc / sheet / deck / form" | `docs.open`, `sheets.open`, `slides.open`, `forms.open` | read-only page |
| "open my contacts / Keep / Photos / Meet" | `contacts.open`, `keep.open`, `photos.open`, `meet.open` | read-only page |
| "find a YouTube video on CrashLoopBackOff" | `youtube_search`, `youtube.search` | read-only |
| "play it" | `youtube_play` - hands the URL to the browser | low |
| "summarise that video" | `youtube_summary` - public captions, local extractive summary | low |
| "close that tab", "click the Download button", "fill this form" | `chrome_command`, `chrome_run_plan` | engine-gated |

Two different mechanisms sit behind that table, and the difference matters:

- **Gmail and Calendar go through the Google API** with the connection you
  already made in the Life Manager (`app/integrations.py`): one encrypted token,
  one refresh path, one disconnect control.
- **Drive, Docs, Sheets, Slides, Forms, Contacts, Keep, Photos, Meet and the
  YouTube pages are opened in Chrome** through the extension and native host.
  AETHER opens the page and reads it; it does not use a Drive or Docs API, so it
  cannot edit a document, move a file or change sharing from the chat.

## Nothing is sent or created without you

The model has no tool that approves or executes anything.

- `gmail_propose_send` and `calendar_propose_event` create a **pending approval
  row**, bound to the device credential of the conversation that asked, valid
  for five minutes. They send nothing and create nothing.
- The exact recipient, subject and body (or event title, start and end) appear
  in the chat's "Needs you" panel. Approve there and the existing approve route
  re-checks the credential, the expiry and the Google connection immediately
  before the Gmail or Calendar call; Reject writes nothing.
- The same rows also appear in the Life Manager's pending approvals list.

## What is not there

- **Gmail:** one plain recipient per proposal. No cc, bcc, attachments, labels,
  archive, delete, or mark-as-read. A request for two recipients is refused, not
  quietly sent to one.
- **Calendar:** primary calendar only; create/update/delete go through the
  approval queue, not through chat.
- **Drive and the rest of Workspace:** page opening and reading only. No Drive
  search API, no file upload, no Sheets cell edits, no sharing changes.
- **YouTube:** no Data API. Search reads the public results page, playback is a
  visible handoff to the browser, and summaries come from the public caption
  track - a video without captions fails honestly instead of inventing content.
- **Contacts:** the browser page. Reading Google Contacts through the API needs
  its own opt-in scope and is not wired to chat.

## What has to be set up first

1. Google connected in the Life Manager: an OAuth client id and secret for this
   machine, then "Connect Google". Gmail needs the read-only and send scopes,
   Calendar needs the events scope - that is the scope set the connection asks
   for. See [GMAIL-READONLY.md](GMAIL-READONLY.md).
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
- `app/static/approvals.js` - which pending approvals the chat card shows, and how
- `app/integrations.py` - OAuth, token store, approval queue, Gmail and Calendar execution
- Tests: `tests/test_google_tools.py`, `tests/test_chat_approval_card.py`,
  `tests/test_browser_skills.py`
