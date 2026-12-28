# whatsapp-shop-assistant

A WhatsApp employee for a small shop: it answers the twenty questions every
customer asks, takes the order, keeps it, and hands the customer to a human when
it does not understand.

Built for the shops outside the big cities: a koshary place, a sandwich counter, a
home kitchen. They already run their business on WhatsApp. What they lose is the
message that arrives while they are frying, and the customer who asks "بكام؟" and
never hears back.

Rule based on purpose: no model, no API key, no internet, no bill. The shop's own
menu is the only thing it knows, and it says so when it does not know something.

Standard library only. Python 3.9+.

## What it handles

| the customer writes | the shop answers |
| --- | --- |
| السلام عليكم / ازيك | a greeting with the shop's name and a hint to the menu |
| عندك ايه؟ / المنيو | the menu with prices, and the delivery fee |
| بكام الكشري الكبير؟ | that dish's price |
| فاتحين لحد امتى؟ | the hours from the shop's own settings |
| فين مكانكم؟ | the address |
| عايز ٢ كشري وسط وكمان رز بلبن | a summary and a total, then asks to confirm |
| ايوه | asks for the address if delivery is charged, then records the order |
| طلبي فين؟ | the last order's code and status |
| الغي الطلب | cancels the last open order |
| عايز حد يكلمني | flags the conversation for a human |
| two messages it cannot read | hands over to a human instead of guessing |

## Quick start

```bash
python3 shop_assistant.py demo --out out/demo
```

That runs a scripted conversation on a throwaway database: a greeting, the menu, a
price question, hours, address, a two-item order with a confirmation and an
address, a status check, and a customer whose two messages are not understood so
the shop hands them to a human.

A shop of your own:

```bash
python3 shop_assistant.py --db shop.db shop init --name "كشري التحرير" \
    --hours "من ١٠ الصبح لـ ١٢ بالليل" --address "شارع أحمد عرابي، الفيوم" --delivery-fee 10
python3 shop_assistant.py --db shop.db product add --name "كشري وسط" --price 45 --alias "كشري,وسط"
python3 shop_assistant.py --db shop.db product add --name "رز بلبن" --price 20 --alias "رز"

python3 shop_assistant.py --db shop.db say --phone 01011112222 --text "عايز ٢ كشري"
python3 shop_assistant.py --db shop.db chat --phone 01011112222     # talk to it
python3 shop_assistant.py --db shop.db orders list
python3 shop_assistant.py --db shop.db orders status --code 4MVG --set out_for_delivery
```

## How it understands Egyptian Arabic

Everything starts with `normalize()`: Arabic-Indic digits become ASCII, diacritics
and tatweel are dropped, `أ إ آ` fold to `ا`, `ى` to `ي`, `ة` to `ه`, punctuation
becomes a space, and **the definite article is dropped from each word**, so
`الكشري` and `كشري` are the same dish. That one line is why a customer can type
like a customer.

Then three steps:

1. **Intent** (`detect_intent`): one label per message, checked in order so that
   `الغي الطلب` is a cancellation and not a status question. The label set is
   greeting, menu, price, order, status, cancel, hours, place, human, thanks, yes,
   no, unknown.
2. **Products** (`extract_items`): every product whose name or alias appears in the
   message, with the quantity written just before it, in the order written. Spans
   are claimed left to right and a longer name wins, so `كشري كبير` is not read as
   the alias `كشري`. This is what makes `عايز ٢ كشري وسط وكمان رز بلبن` one order
   with two lines.
3. **Quantity** (`parse_qty`): digits first, then Egyptian number words
   (`تلاته`, `عشره`, `عشرين`).

## The order, as a small state machine

```
idle ──"عايز ٢ كشري"──► confirm ──"ايوه"──► address (only if a delivery fee) ──► order
                         │
                         └──"لا"──► idle
```

The draft lives in the conversation row, so a customer can answer hours later and
carry on. An order is written with its items in one transaction; the code is four
characters from an alphabet with no `0/O` or `1/I`, because it is read out loud.

## When it does not understand

Two messages in a row that it cannot place, and it stops guessing: the
conversation is flagged for a human and the customer is told someone will reply.
That is the honest failure mode for a shop - a wrong order costs more than a slow
reply. Status and cancel still work while a conversation is handed over, because
those are the two things a waiting customer actually needs.

## The webhook

```bash
python3 shop_assistant.py --db shop.db serve --port 8000
```

- `GET /health` → `{"status": "ok"}`
- `POST /webhook` → accepts the WhatsApp Cloud API payload
  (`entry[].changes[].value.messages[]`), answers one message, and returns
  `{"replies": [{"to": ..., "text": ...}], "intent": ..., "order": ...}`.
- Status callbacks and non-text messages are acknowledged with an empty reply list,
  which is what Meta expects.
- With `--token` and `--phone-id` (or `WHATSAPP_TOKEN` / `WHATSAPP_PHONE_ID`) it also
  posts the reply to Meta's documented `/messages` endpoint.

**Honest about that last line:** the sending code follows the documented Cloud API
shape, but it has not been run against a live WhatsApp number here - that needs a
verified business account and a token. What is tested is everything up to the
send: the payload parsing, the conversation, and the reply.

## Tests

```bash
python3 -m unittest discover -p 'test_*.py'
```

34 tests: Arabic normalisation and the definite article, Arabic-Indic digits,
number words, money parsing and formatting, every intent including the cancel
beats status case, alias matching, the longer-name rule, two items in one message,
the greeting, the menu, a price question, hours and address, the full order flow
(confirm → address → order with the right total), status, cancelling, the two-miss
handoff, status still working after a handoff, message logging, empty input, the
Cloud API payload reader (text, status callback, image), the webhook over a real
socket (reply, ignored callback, bad JSON, health), and the CLI.

## What it does not do yet

- **One shop per database.** No branches, no per-branch menus.
- **No media.** A customer sending a voice note or a photo gets the "I did not
  understand" path. Voice notes are how half of Egypt orders.
- **No payment.** Cash on delivery only; the bot records the order, it does not
  collect money.
- **No model.** It is rules and aliases, so a phrasing nobody anticipated is a
  miss. The handoff is the answer to that, and the message log is what you read to
  add the next alias.
- **No dashboard.** Orders and the message log are in SQLite; `orders list` is the
  screen for now.
- **No signature check on the webhook.** Meta signs payloads; this does not verify
  the signature yet, so put it behind your own gateway before it faces the internet.

## Licence

MIT.
