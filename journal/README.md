# Signal journal

Written by the hourly GitHub Action (`.github/workflows/watch.yml`):

- `signals.json`: every entry that was pushed to the phone, and how it ended
  (target, stop, or closed after 24 candles), in R after fees.
- `review-<n>.md`: a review after every 15 settled signals, with suggestions.
  Nothing changes the rules automatically.

These are the signals' results, not your fills. Not financial advice.
