# ruff: noqa: E501
from datetime import datetime, timezone

from app.connectors.microsoft.calendar import normalize_event
from app.connectors.microsoft.common import parse_graph_datetime
from app.connectors.microsoft.mail import normalize_message
from app.ingestion.chunking import TARGET_CHARS, chunk_item
from app.ingestion.text import body_to_text, html_to_text, strip_quoted_reply


def test_strip_outlook_reply_header():
    text = "Sounds good, let's do Friday.\n\nFrom: Asha Rao <asha@acme.com>\nSent: Monday\nTo: CEO\nSubject: Re: plan\n\nOld stuff"
    assert strip_quoted_reply(text).strip() == "Sounds good, let's do Friday."


def test_strip_gmail_and_quote_markers_and_signature():
    assert (
        strip_quoted_reply("Yes.\nOn Mon, 3 Nov 2026 at 10:00, Bob <b@x.com> wrote:\n> hi").strip()
        == "Yes."
    )
    assert strip_quoted_reply("Approved\n> earlier").strip() == "Approved"
    assert strip_quoted_reply("Ok\n--\nBob\nVP Sales").strip() == "Ok"
    assert strip_quoted_reply("Plain message, nothing quoted.") == "Plain message, nothing quoted."


def test_html_to_text():
    html = "<html><head><style>p{}</style></head><body><p>Hello&nbsp;<b>CEO</b></p><div>Line 2</div><script>x()</script></body></html>"
    text = body_to_text({"contentType": "html", "content": html}, strip_quotes=False)
    assert text == "Hello CEO\n\nLine 2"
    assert "x()" not in html_to_text(html)


def test_parse_graph_datetimes():
    assert parse_graph_datetime("2026-11-27T09:30:00.0000000", "UTC") == datetime(
        2026, 11, 27, 9, 30, tzinfo=timezone.utc
    )
    assert parse_graph_datetime("2026-11-27T09:30:00Z") == datetime(
        2026, 11, 27, 9, 30, tzinfo=timezone.utc
    )
    ist = parse_graph_datetime("2026-11-27T15:00:00.0000000", "Asia/Kolkata")
    assert ist == datetime(2026, 11, 27, 9, 30, tzinfo=timezone.utc)
    assert parse_graph_datetime(None) is None


def _message(**over):
    m = {
        "id": "AAMkMsg1",
        "conversationId": "conv-1",
        "subject": "Q3 budget",
        "body": {"contentType": "text", "content": "Please approve by Friday.\n\nFrom: x\nSent: y"},
        "bodyPreview": "Please approve by Friday.",
        "from": {"emailAddress": {"name": "Asha Rao", "address": "Asha@Acme.com"}},
        "toRecipients": [{"emailAddress": {"name": "CEO", "address": "ceo@contoso.example"}}],
        "ccRecipients": [{"emailAddress": {"name": "", "address": "not-an-email"}}],
        "receivedDateTime": "2026-11-20T08:00:00Z",
        "webLink": "https://outlook.office365.com/owa/?ItemID=1",
        "importance": "high",
        "isRead": False,
        "inferenceClassification": "focused",
    }
    m.update(over)
    return m


def test_normalize_message():
    item = normalize_message(_message(), "inbox")
    assert item.source == "mail" and item.external_id == "AAMkMsg1"
    assert item.body_text == "Please approve by Friday."
    assert item.author and item.author.email == "asha@acme.com"
    assert [p.role for p in item.people] == ["from", "to"]  # invalid cc address dropped
    assert item.extra["folder"] == "inbox" and item.extra["importance"] == "high"


def test_normalize_event():
    item = normalize_event(
        {
            "id": "evt1",
            "subject": "Board prep",
            "start": {"dateTime": "2026-11-27T10:00:00.0000000", "timeZone": "UTC"},
            "end": {"dateTime": "2026-11-27T11:00:00.0000000", "timeZone": "UTC"},
            "organizer": {"emailAddress": {"name": "EA", "address": "ea@contoso.example"}},
            "attendees": [
                {
                    "emailAddress": {"name": "CFO", "address": "cfo@contoso.example"},
                    "status": {"response": "accepted"},
                }
            ],
            "location": {"displayName": "Boardroom"},
            "onlineMeeting": {"joinUrl": "https://teams.microsoft.com/l/meetup-join/x"},
            "isCancelled": False,
        }
    )
    assert item.occurred_at.hour == 10 and item.ends_at and item.ends_at.hour == 11
    assert item.extra["location"] == "Boardroom"
    assert item.extra["attendee_responses"] == {"cfo@contoso.example": "accepted"}
    chunks = chunk_item(item)
    assert chunks[0].startswith("Meeting: Board prep") and "Attendees: CFO" in chunks[0]


def test_long_body_is_split_with_headers():
    item = normalize_message(
        _message(body={"contentType": "text", "content": ("word " * 2000)}), "inbox"
    )
    chunks = chunk_item(item)
    assert len(chunks) > 1
    assert all(c.startswith("Email: Q3 budget") for c in chunks)
    assert all(len(c) < TARGET_CHARS + 300 for c in chunks)
