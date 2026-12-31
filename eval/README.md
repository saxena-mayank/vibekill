# Evaluating the scope check

`eval/run.py` scores the "PR comprehension" output against labels that a person wrote.
It runs with `--provider none`, so it measures only the deterministic part.

```bash
python eval/run.py            # the synthetic cases in eval/cases
python eval/run.py -v         # also list every wrong label
python eval/run.py --json     # machine readable
```

## What the numbers mean

For every labelled file the tool puts it in one group. A file counts as "flagged" when the
group is UNTRACED or INCIDENTAL, the two groups a reviewer is asked to look at.

- **precision**: of the files the tool flagged, how many were flagged in the labels
- **recall**: of the files flagged in the labels, how many the tool flagged
- **structural signals**: the same, for `isolated_file`, `single_implementation`,
  `duplicate_function` and `size_vs_intent`

## The synthetic cases

`eval/cases/*.toml` are written by hand for this repository. Each starts with a
`SYNTHETIC` comment and has `synthetic = true`. They are small and made to be clear, so a
high score here shows the rules work as designed. It says little about how the tool
behaves on a real project. Case 12 is a deliberate miss (synonyms) and stays in.

## Adding your own real PRs (10 to 15 recommended)

The point is to compare the tool with a person's judgement on code the tool has never
seen. Do the labelling before you look at the tool's output, or the labels will drift
towards what the tool says.

1. Pick merged or open PRs from a repository you have cloned. Prefer a mix: some clean,
   some where you or a reviewer said "why is this here?".
2. Copy `eval/real.example.toml` to `eval/real/<name>.toml` (that folder is git-ignored,
   because real code may be private).
3. Fill in `[source]` with the repository path and the base and head refs, and the PR
   `title` and `body` as they were written.
4. Label **every changed file** under `[expected]`, using your own review comments:
   - `CORE` the change needs this file to do what the PR says
   - `SUPPORTING` tests, config, docs or wiring that go with the core change
   - `INCIDENTAL` formatting, a pure rename, moved code, a generated or lock file
   - `UNTRACED` you would ask the author why it is there
   - `UNCLASSIFIED` only when the PR gave no description at all
5. List any structural signals you agree with under `expected_signals`, for example
   `"isolated_file:utils/date.py"`.
6. Run `python eval/run.py --cases eval/real -v`.
7. Read the wrong labels one by one. For each, decide whether the tool or your label was
   wrong, and write the reason down. Do not edit a label just to make a number go up.
   If you do correct a label, note that you did.

Report real results as "N PRs, M files, labelled by <who>". Do not mix them with the
synthetic numbers.
