# Changelog

## 1.5.1

- New `batch_open_hour` setting: review and revision batches wait in Scheduled and open once a day at that hour (America/New_York), collecting proposals meanwhile. Default `-1` keeps opening them immediately.

## 1.5.0

- Preserve the author's proposal explanation separately from the reviewer's recommendation and options.
- Present distinct Proposed and Reviewer sections in owner views and review lists.
- Make send-back briefs follow the reviewer recommendation, with explicit owner overrides and a required explanation of addressed review points.
