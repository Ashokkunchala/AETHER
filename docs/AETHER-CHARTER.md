# AETHER charter - what it is for, and where it stands

December 13, 2026. This is the current, one-page answer to "what is AETHER for?"
and "how much of it works?". Older documents describe intent at the time they
were written: `ABILITIES.md` is the November blueprint, `CATEGORY-STATUS.md` is
the November status by the old six categories, `PROJECT-OVERVIEW.md` and
`AETHER_README.md` are overview and legacy entry point. Where they disagree with
this page, this page and the code win.

## What AETHER is for

AETHER is one local assistant that runs on Ashok's Windows laptop with an Android
companion on his phone. It should hold a natural voice conversation, remember
what matters about him across sessions, run real tools on his machine and in his
own accounts, teach him the technical material he is working through, and help
with his DevOps and job work. It runs on his hardware and his own provider keys;
it does not act on his accounts without his approval.

## Status of the eight capabilities

Evidence levels are separate: code read, tests run here, and acceptance on his
own Windows laptop and phone. A green build is not device acceptance.

1. Written task definition - this page. Purpose above, status below, kept current.
2. Voice - works, local-first. TTS through local piper by default, with optional
   ElevenLabs (needs a paid subscription, key and voice id) and Android speech;
   STT through Gemini, faster-whisper or vosk; realtime conversation through
   Gemini Live. The installer verifies the audio packages.
3. Model - works. Gemini is the default text and live model; OpenRouter and Groq
   are adapters behind the same routing. Needs the user's own API keys.
4. Agentic coding environment - works per command, not as one loop. Shell
   execution requires confirmation for a dangerous-command head list
   (`aether/control/shell.py`); files can be created and edited; git and devops
   helpers exist. There is no single edit-run-tests-iterate tool yet.
5. Tool integrations - split.
   - Google Calendar: real OAuth adapters in `app/integrations.py`, reachable
     from the typed chat. `calendar_upcoming` reads the primary calendar;
     `calendar_propose_event` proposes one exact event and writes nothing.
     (The live voice loop has its own smaller read-only tool list -
     time, reminders, saved memories - so neither Google tool is callable by
     voice yet.) The event is created only when he approves that exact card with
     his own device credential, inside the five-minute window, through the same
     approval queue the Life Manager uses.
   - Gmail: reachable from the typed chat now. `gmail_search` and `gmail_read`
     are read-only tools over the same connection; `gmail_propose_send` proposes
     one exact recipient, subject and body and sends nothing. The message goes
     out only when he approves that card in the chat's "Needs you" panel (or the
     Life Manager) with his own device credential inside the five-minute window.
     One plain recipient: no cc, bcc, attachments, labels, archive or delete.
   - Other Google products: Drive, Docs, Sheets, Slides, Forms, Contacts, Keep,
     Photos, Meet and the YouTube pages open and read in Chrome through the
     extension (read-only page skills). There is no Drive or Docs API client, so
     no document edits, file moves or sharing changes from chat.
   - YouTube: search, visible playback and public-caption summaries work with no
     API key, by reading the public results page, and all three are assistant
     tools. See [GOOGLE-IN-CHAT.md](GOOGLE-IN-CHAT.md). There is no YouTube Data API
     client, so channel and playlist data are out of reach and the page reader
     breaks if YouTube changes its markup.
6. Long-term memory - works and is local. Typed memory categories, a local
   vector store when Chroma and sentence-transformers are installed, document
   memory, notes, expenses and habit stores in SQLite. Secret-shaped values are
   refused rather than saved.
7. Wake word - partial. openWakeWord is wired in, but the spoken trigger is the
   bundled `hey_jarvis` model; `aether` is not a bundled model and can never
   match. The removed browser UI used "Hey Aether"; the terminal keeps the bundled trigger. No trained AETHER detector exists.
8. Phone reachability - local network only. The Android app talks to the HTTPS
   backend on the same Wi-Fi with a device token held in Keystore. There is no
   tunnel or cloud deploy in the repository, so it does not work away from home.

## What this page is not

It is not a claim that every ability in `ABILITIES.md` is finished, and not a
substitute for running the installer and the app on the laptop and phone. When a
capability changes, update this page in the same pull request.
