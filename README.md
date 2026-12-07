# Fnc-Eitaa

## Async HTTP and date-based history

Account networking and the Eitaayar/public-page paths use `httpx.AsyncClient`;
the `requests` and `beautifulsoup4` dependencies have been removed. HTML is parsed
with `lxml` only for compatibility with the legacy public-page path. Personal
accounts use RPC directly for membership and history without reading HTML.
Membership logic is unchanged.

```python
import time
from fnceitaa import AccountClient, AccountMessage

async with AccountClient("account.eitaa") as client:
    latest: list[AccountMessage] = await client.load_history(chat_id="@eitaa", limit=100)
    yesterday: list[AccountMessage] = await client.load_history(
        chat_id="@eitaa", limit=3, offset_date=int(time.time()) - 86400,
    )
    members = await client.get_member_count(chat_id="@eitaa")
```

Only `chat_id` is required; `limit` defaults to 100 and `offset_date` is optional.
Without a date, the latest messages are returned. With a date, messages at or
before that time are selected using ID pagination and local comparisons.
`limit` applies to the returned results, not the number of messages scanned.
At the end of the history, fewer than `limit` messages may be returned.
`offset_date` accepts Unix seconds, Unix milliseconds with a value of
`>= 10**11`, and `datetime`. A datetime without a timezone is interpreted as UTC.
`history` is an alias for `load_history`; both return `list[AccountMessage]`.
The existing `get_history`, `iter_history`, and `get_history_page` methods are
also preserved.

Broadcast `AccountMessage.views` counts of `1` or `None` are refreshed using the
native `messages.getMessagesViews` RPC with `increment=False`. `load_history`
selects the requested posts first, so skipped pages do not trigger view requests.
View batches contain at most 30 IDs: the live endpoint can return placeholder ones
for positions after the first 30 even when those counters are already available.
Only unresolved posts are rechecked individually after 2, 4, 8 and 16 seconds;
resolved counts stop immediately. These waits are asynchronous and exclude RPC
execution time. Customize them with
`AccountClient("account.eitaa", views_retry_delays=(2, 4, 8, 16))`, or use `()`
for one immediate refresh without follow-up requests.

Eitaa exposes no counter-ready flag. A count that remains `1` may be genuine or
still loading; it is preserved as `1` with `message.views_uncertain == True`.
Missing data remains `None` with the same flag. A resolved count (including zero)
has `views_uncertain == False`. Do not treat repeated ones as proof of readiness
when calculating statistics; inspect this flag if confirmed counts are required.

Cancelling an account request does not replay an in-flight send; its slot remains
occupied until the async request finishes within its deadline. Payload format,
size checks, and disabled redirects are preserved for account requests.
Use a context manager to clean up after use.

## Simple async API — version 0.2.1

Public methods identify the destination with `chat_id`. Sending media requires
only `chat_id`, the file path, and `caption`; use `caption=""` for no caption:

```python
import asyncio
from pathlib import Path
from fnceitaa import AccountClient

async def main():
    async with AccountClient("account.eitaa") as client:
        await client.send_video(
            chat_id="self", video=Path("clip.mp4"), caption="My video"
        )
        await client.send_photo(chat_id="self", photo="photo.jpg", caption="Photo")
        await client.send_voice(chat_id="self", voice="voice.ogg", caption="")
        await client.send_file(chat_id="self", file="report.pdf", caption="Report")
        await client.send_message(chat_id="self", text="Hello", reply_to_msg_id=123)

asyncio.run(main())
```

Video `duration`, `width`, and `height`, and voice `duration` are no longer
required. Unspecified metadata is read from the actual file using PyAV, which is
installed with the library. File inspection runs outside the async event loop.
Invalid files are rejected before upload; no format conversion is performed.
Voice messages must use Ogg/Opus.

**Migrating from 0.1:** The `peer=` and `to_peer=` parameters have changed to
`chat_id=`, and `from_peer=` in forwarding/copying has changed to `from_chat_id=`.
The `resolve_peer` method name and Peer models are unchanged. Use `photo=` for
photos, `video=` for videos, `voice=` for voice messages, and `file=` for documents.
A caption must now be supplied explicitly when sending media directly. Positional
destination and file arguments retain their order, with the caption as the third
argument. Reply, silent, random_id, progress, and metadata overrides are optional.
The protocol-level API and queue data have not changed. Reusing an `UploadedFile`
for video/voice requires explicit metadata because that object retains only the
file header; pass the original path for automatic inspection.

The package and import name remains `fnceitaa`; renaming the checkout directory
does not change it. `Client` is for Eitaayar/public pages; the account media
methods above belong to `AccountClient`.

### Album captions

```python
from fnceitaa import MediaItem, MediaKind

await client.send_album(
    chat_id="self",
    items=[
        MediaItem("photo.jpg"),
        MediaItem("clip.mp4", kind=MediaKind.VIDEO),
    ],
    caption="My album caption",
)
```

`caption` is optional and applies to the first album item; other items retain
their captions. If the first item already has a caption, an explicit `caption`
replaces it. Passing `None` or omitting the argument preserves individual
captions; `caption=""` clears the first item's caption. Input `MediaItem`
objects are not modified. The same parameter is supported by
`client.media().send_album` and `client.queue(...).enqueue_album`.

Delivery check on October 21, 2026: 84 successful channel checks, zero recorded
failures, 3 out-of-scope cases, and 36 passing offline tests.
See the [delivery report, setup, and validation scope](docs/DELIVERY_CHECK.md).

## Install directly from GitHub

With Python 3.10 or later and Git installed, run this in your virtual environment:

```sh
python -m pip install "git+https://github.com/HamidrezaBakhshi8118/FNC-Eitaa.git"
```

For development and testing local changes, run from the repository root:

```sh
python -m pip install -e .
python -m examples.account_login --live
```

The `examples` modules run only from the repository and are not installed with
the package. Installing directly from GitHub retrieves the latest code published
in the repository; local changes are not included until they have been pushed.

## Persian and English documentation site

Installation, login and sessions, messages, media, updates, the SQLite queue, and
the API reference are available on the [documentation site](docs/index.html).
To preview it, serve only the docs directory:

```sh
python -m http.server 8765 --bind 127.0.0.1 --directory docs
```

Then open `http://127.0.0.1:8765`. The site includes search, language switching,
light/dark themes, and code copying. Method and model references are generated
from the project code:

```sh
python tools/build_docs.py
python tools/build_docs.py --check
```

To publish with GitHub Pages, select `/docs` as the source directory.
Maintenance and publishing details are in the [site guide](docs/SITE.md).

Suggested reading order: [installation and quickstart](docs/index.html#fa/installation) →
[login and sessions](docs/index.html#fa/sessions) → [destinations and dialogs](docs/index.html#fa/peers) →
[messages](docs/index.html#fa/messages). To choose the next test, see
[validation status and limitations](docs/index.html#fa/validation) and
[troubleshooting](docs/index.html#fa/errors).

An async Python library for sending with an **Eitaayar** token and reading
public Eitaa pages. A personal-account client, `AccountClient`, has also been
added; real OTP login and reconnection without OTP have been confirmed by the
user. Two-step verification and session errors have local tests and require
separate live acceptance checks.

Protocol discovery, core transport, login, and sessions are implemented.
Run instructions are in [Step 3](docs/ACCOUNT_STEP_3.md), and login-response
compatibility details are in [LOGIN_DECODING.md](docs/LOGIN_DECODING.md).
To test login with your own account, enter your phone number and code only in
the terminal:

```sh
python -m examples.account_login --live
```

After a successful login, run the same command again to check reconnection
without OTP. The `account.eitaa` file is confidential. Without `--live`, the
example only displays offline instructions.

You can enter an Iranian mobile number as `09…` (11 digits, such as
`09120000000`); the program automatically converts it to `+98…`. Persian and
Arabic digits are also accepted. The `+98912…` and `0098912…` formats remain
supported. This behavior is the same for interactive login and `request_code()`;
replace the example number with your own.

### Login when starting the program

`async with AccountClient(...)` first checks the session. If no session exists
or the server explicitly invalidates it, the client prompts for the phone
number, code, and any two-step verification password in the terminal, saves
the session, and then runs the code inside the block:

```python
import asyncio
from fnceitaa import AccountClient

async def main():
    async with AccountClient("account.eitaa") as client:
        sent = await client.send_message("self", "Test message")
        print(sent.id)

asyncio.run(main())
```

A valid session causes no prompts. `await client.start()` provides the same
behavior without a context manager; call `await client.disconnect()` when done.
For programmatic login or a service without a terminal, pass `auto_login=False`
and use `request_code`, `sign_in`, and `sign_in_password`. `connect()` remains a
low-level API without prompts. The phone number is visible while typing; after
a valid number is entered, a code is requested without a yes/no confirmation.
The login code and two-step verification password remain hidden and are not
saved to a file.
If `FLOOD_WAIT` occurs during interactive login, the wait time is displayed and
the program exits with status 1 without a traceback; run it again after that
time. With programmatic login using `auto_login=False`, the error is still
returned to the caller. A network error or an unknown send result does not
trigger another login or resend the message.

### Sessions without a separate password

The default file is `account.eitaa`. On Windows, its contents are protected by
the Windows account's DPAPI; the program does not ask for a separate session
password. Usage remains the same:

```python
async with AccountClient("account.eitaa") as client:
    me = await client.get_me()
```

A phone number, login code, and Eitaa two-step verification password, if enabled,
are still required for a new login. Opening the file in an editor does not
reveal readable JSON or a token. Programs running under the same Windows account
can use the operating system's protection; this does not guarantee that the
owner of that account cannot recover the contents. Copying the file to another
device or operating-system account usually makes it unusable and requires a
new login.

On macOS/Linux, a random key is stored in the operating system's Keychain or
Secret Service/KWallet, and the file is encrypted with AES-GCM. The system key
store must be available and unlocked; the program does not request a session
password or save a plaintext file when a secure store is unavailable.

To convert an old JSON session without a password or login-code request, run:

```sh
python -m fnceitaa.session_migrate account.session
```

The old file is preserved; after confirming a connection with the new file,
delete the unprotected copy yourself. The old path
`AccountClient("account.session")` now points to `account.eitaa`; if only the
old file exists, the program displays migration instructions.
SQLite queues and checkpoints are separate and are not migrated or encrypted.
To continue using their previous state, pass their paths explicitly to
`client.queue(path)` and `client.updates(path)`.

## Account destinations and dialogs — Step 4

Channel test results are recorded in the [delivery report](docs/DELIVERY_CHECK.md).
Test files and temporary development tools were removed from the delivered
version.

Using the same saved session:

```sh
python -m examples.account_dialogs --live
python -m examples.account_dialogs --live --peer "@eitaa"
```

`resolve_peer` resolves a username to the destination's actual identity;
`get_dialogs`, `iter_dialogs`, and `get_dialogs_page` read dialogs with pagination.
`AccountPeer` stores the type, ID, and access hash for that account.
Reading dialogs and resolving usernames were checked with a real session on
October 17, 2026. Multi-page pagination still requires live acceptance testing.
Examples, cache rules, and limitations are in the [Step 4 guide](docs/ACCOUNT_STEP_4.md).

## Account messages — Step 5

`AccountClient` now provides `send_message` with replies, `get_message`,
`get_history`, `iter_history`, and `get_history_page`. Reading messages and two
pages of public-channel history were checked with a real session. Sending text
to self, reading that message, replying, and reading self-chat history were
also confirmed by the user running the example.

```sh
python -m examples.account_messages history --live --peer "@eitaa" --limit 5
python -m examples.account_messages send --live --peer self
```

The second command displays the text and destination before sending and asks
for `yes` confirmation. A send with an unknown result is not retried
automatically. Reply testing and random ID management are covered in
[Step 5](docs/ACCOUNT_STEP_5.md).

## Account updates — Step 6

`AccountUpdates` receives new-message, edit, and deletion events through polling
and saves its checkpoint separately from the session:

```sh
python -m examples.account_updates --live --show-text
```

After `Updates ready`, send yourself a test message in the Eitaa app. A `new`
event should appear; then test editing and deleting the same message separately.
A fresh start uses the current state; subsequent runs resume from the checkpoint.
Delivery is at least once; an unrecoverable gap is reported as an error.
Read-only connection and state saving have been checked. The user confirmed live
delivery of all three event types for saved messages and recovery of messages
received while offline using `--replay-pts 1`. Normal resumption after stopping,
without this option, has not yet been confirmed.
The API, adding channels, resumption after disconnection, and limitations are
covered in [Step 6](docs/ACCOUNT_STEP_6.md).

## Message operations — Step 7

`AccountClient` provides `edit_message`, `delete_messages`, `forward_message`,
`forward_messages`, and `copy_message`. Before each operation, the command-line
example displays the destination and IDs and asks for `yes` confirmation.
Without `--live`, it only displays offline instructions:

```sh
python -m examples.account_actions edit
```

The user confirmed editing, forwarding, copying, and local deletion, along with
reading messages again in their self-chat. Displaying copies without an author
and using other destinations still require separate acceptance checks.
Write requests are not retried automatically; unknown results include tracking
IDs. Rules for shared deletion, copies without an author, and test commands
are in [Step 7](docs/ACCOUNT_STEP_7.md).

## Account media — Step 8

`AccountClient` provides `upload_file`, `send_file`, `send_photo`, `send_video`,
`send_voice`, `send_album`, and `download_media`. Uploads are chunked; completed
downloads are saved to the selected path and return a SHA256 hash. Media metadata
and `grouped_id` are also available on messages. The user confirmed sending and
downloading documents/photos/voice/videos and a two-photo album in their self-chat.
A fresh channel run also confirmed photo albums, photo/video albums, two-document
albums, and downloads of their items. Files larger than 2 MiB and other
destinations remain to be tested.

For an initial test with an existing session and the small file in the project:

```sh
python -m examples.account_media send --live --peer self --file examples/media_sample.txt
```

Before uploading, the command displays the file and destination and asks for
`yes`. Without `--live`, no request is sent. Voice format, video metadata,
albums, downloads, and transfer-resumption limitations are covered in the
[Step 8 guide](docs/ACCOUNT_STEP_8.md). This API uses an account session; the
`Client` example with an Eitaayar token below uses a separate API.

## Full information and members — Step 9

`AccountClient` now provides `get_full_user`, `get_full_group`,
`get_full_channel`, and `get_chat_info` for full destination information.
Use `get_member_count` for member counts, `get_members_page`/`iter_members` for
paginated member lists, and `get_member` for a person's role, subject to the
account's permissions.

```sh
python -m examples.account_profiles info --live --peer self
```

Live retrieval of the user's own profile and the public Eitaa channel's
information succeeded. Other members and groups still require live acceptance
testing. An unavailable count is `None`. API details, filters, and access
restrictions are in the [Step 9 guide](docs/ACCOUNT_STEP_9.md).

## Persistent SQLite queue — Step 10

`AccountClient.queue()` stores events and checkpoints together in the inbox and
keeps text, edit, delete, forward, copy, and media requests in the outbox.
Enqueuing is different from sending; operation states and IDs survive program
restarts. An unknown result is not resent automatically.

```sh
python -m examples.account_queue enqueue --live --peer self --key phase10-test-1
```

This command only stores text in the queue. Local tests and process-interruption
tests have been performed; live queue acceptance testing remains outstanding.
The API, states, limitations, and staged testing are covered in the
[Step 10 guide](docs/ACCOUNT_STEP_10.md). The database contains message content
and is not encrypted; tokens, passwords, and OTPs are not stored in it.

## Installation

Python 3.10 or later:

```sh
python -m pip install -e .
```

## Sending text and files

Set the `EITAAYAR_TOKEN` environment variable. Sending requires the token to
have access to the destination.

```python
import asyncio
import os
from fnceitaa import Client

async def main():
    async with Client(token=os.environ["EITAAYAR_TOKEN"]) as client:
        message = await client.send_message("@yourchannel", "Hello")
        print(message.id)
        await client.send_file("@yourchannel", "photo.jpg", caption="Photo caption")

asyncio.run(main())
```

`send_file` sends a local file to the public file-upload endpoint; its output
type is currently `DOCUMENT`. It does not implement specialized voice or album
sending.

## Reading public information

```python
async with Client() as client:
    info = await client.get_chat_info("@eitaa")
    message = await client.get_message("@eitaa", 123)
    if message is not None:
        print(message.text)
```

`get_info` is a compatibility alias for `get_chat_info`. These two methods and
`get_message` require a public username; private chats cannot be read using
numeric IDs.

## Receiving public messages

```python
from fnceitaa import Client, Router

router = Router()
client = Client(router=router)

@router.on_message()
async def on_message(message):
    print(message.id, message.text)

await client.run_polling(["eitaa"], interval=3)
```

Examples containing `await` must run inside an async function. Polling starts
from the latest message on its first check and delivers new messages present
on the page in ID order. Messages that leave the page's window before the next
check may be missed. This approach does not provide edit/delete events or
private-account history.

An error in one handler does not prevent the others from running, but it is
reported after they finish. During polling, failed messages are retried;
handlers must tolerate duplicates. To stop, use `client.stop_polling()` or
cancel the task.

## Errors and limitations

- Sending without a token/connection, unsuccessful responses, and invalid IDs:
  `APIRequestError`.
- Message deletion: `UnsupportedOperationError` until account transport is implemented.
- `session_name` is currently a label and does not create a session file.
- This version's transport is independent and does not depend on another Eitaa
  SDK. HTTP requests have connection/read timeouts. Cancelling a task does not
  necessarily stop the request thread. Changes to public HTML may require
  parser updates.
- Live sending and server-response compatibility have not yet been tested with
  a real token.
- Reading public-channel information, listing the latest messages, and fetching
  a message by ID were successfully checked on the public `eitaa` channel on
  October 14, 2026.

## Examples and development

The introductory token and public-page guide is [docs/STEP_1.md](docs/STEP_1.md).

```sh
python -m examples.step1 --help
python -m examples.step1 info eitaa
```

Test files and live acceptance tools from the development phase were removed
from the release-ready version; consult Git history to find them. Test coverage
described in the step notes records development history and does not imply that
the current version contains a `tests` directory.

Account-client roadmap: [docs/ROADMAP.md](docs/ROADMAP.md).
Initial web-protocol findings: [docs/PROTOCOL.md](docs/PROTOCOL.md).
