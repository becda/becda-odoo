# Becda for Odoo (becda_odoo)

Suggests the **account code of vendor bill lines** using the Becda decision API and learns from the codes your
accountants confirm. Works on Odoo 17 and 18 (one codebase). License: LGPL-3.

## What it does

- **Suggestion.** When a vendor bill line is created, or when you press **Becda suggest** on the bill, the add-on asks
  Becda for the account code. If Becda marks the answer as safe to process without a person, the account is filled in
  and the line shows an **Auto-approved** badge. Otherwise you see the suggested code and the reason as a hint, and
  you choose the account yourself.
- **Learning.** When you post a bill, the final account codes are queued and taught to Becda together with a stable
  line id, so Becda can measure how often its suggestions are accepted.
- **Undo.** When you reset a posted bill to draft or cancel it, the teaching is undone through Becda as a background job.
- **Warm-up wizard.** *Accounting > Configuration > Becda > Warm-up* teaches the approved bills of the last N months
  in groups of 1000, in the background, with a progress bar.
- **Feedback box.** *Accounting > Configuration > Becda > Feedback* sends a bug report, request or accuracy note.
  Please do not write invoice content there.
- **Never in your way.** Every call has a timeout. If Becda cannot be reached, Odoo works as usual and you simply get
  no suggestion. Posting is never blocked; failed teaching is retried later in the background.

## Setup (administrators only)

*Settings > Becda*: Becda address, tenant ID, API key and the hash salt are stored per company and are visible to
administrators only. Use **Test connection** to check the key. Choose which details are sent:
vendor tax number (optionally as a salted hash), product, product category, unit of measure, taxes, analytic account.
Only ids and numbers are sent, never names, descriptions or amounts. Do not change the salt after you start teaching.

## Technical notes

- Only the Python standard library (`urllib`) is used for HTTP. Every request carries the header
  `X-Becda-Client: odoo-17/1.0` or `odoo-18/1.0`.
- Background work (teaching, undo, warm-up) is a queue (`becda.job`) processed by a scheduled action every five
  minutes and triggered right away when work is added.
- Translations: Turkish (`i18n/tr.po`) and English.
