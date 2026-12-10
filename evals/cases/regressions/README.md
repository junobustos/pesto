# Regression cases

A failure that shows up in a run becomes a case here, then stays.

1. Run the suite. It writes `evals/reports/<date>.json`.
2. Promote the failure:

```sh
python -m evals.promote_failure evals/reports/<date>.json \
  --system pesto --case <case-id>
```

3. Read the stub. The gold is copied from the case that failed, plus the
   observed hits. If the gold is still the right contract, set `"status"`
   to `"active"` and commit the file.
4. Drafts are not scored. Active files are part of every later run, including
   the weekly workflow.

The workflow uploads the report and fails when a gated metric regresses
against `evals/baseline.json`. It does not commit new stubs, and it is not a
required status check.
