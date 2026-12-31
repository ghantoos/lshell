# How lshell is released

`pre-release` is where the next version is built and tried. `main` only holds what is ready to be released, and every final version is released from it.

## Which branch: `pre-release` or `main`?

New features go to `pre-release` first. Only an urgent fix for the released version goes straight to `main`.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 380}}}%%
flowchart TD
  F["New feature<br/>branch from pre-release"] -->|pull request| P(["pre-release"])
  B["Urgent fix<br/>branch from main"] -->|pull request| M(["main"])
  P -->|"pull request, when the version is ready"| M
  P -->|"automatic, when the rc version changes"| R["Release candidate on PyPI<br/>0.12.0rc2"]
  M -->|"just release..."| S["Final version on PyPI and GitHub<br/>0.11.2 or 0.12.0"]
  M -.->|"after each release, merge main back"| P
  classDef pre fill:#f2c14e,stroke:#8a6200,color:#171513
  classDef main fill:#0b5d4d,stroke:#0b5d4d,color:#ffffff
  class P,R pre
  class M,S main
```

Yellow is for testing, green is for everyone.

- Merging into `main` publishes nothing by itself.
- To publish a release candidate, change `__version__` in `lshell/variables.py`, for example to `0.12.0rc2`, and `Version` in `rpm/lshell.spec`, to `0.12.0~rc2`, in a pull request to `pre-release`. It is published on PyPI when the pull request is merged. Do not tag it: the tag would publish the same version again, and PyPI refuses that.
- `pip install limited-shell` ignores release candidates, unless `--pre` is added.

## Fixes for 0.11

0.11 is maintained while 1.0 is developed, but it only gets fixes for:

- a crash, or a session that ends or hangs,
- lost data, such as the history,
- something that worked in an earlier version of 0.11,
- a security problem.

Everything else goes to the next version only.

- Start from `main`, with a pull request into `main`, as for any urgent fix.
- The code of the two versions is different: write the fix again in each one, with its own unit test and its own line in the changelog, instead of copying the commit. Fix `pre-release` at the same time, so that 1.0 does not bring the problem back.
- When you merge `main` back, keep the code of `pre-release` where the two conflict.

Once 1.0.0 is released, `main` holds 1.0. The fixes for 0.11 then need a branch of their own, `0.11`, created from its last tag. The `just release` commands only run on `main`, so they have to accept this branch first.

## Which command?

Run it on `main`. The number is counted from the last release, so there is nothing to type.

```mermaid
flowchart LR
  L(["Last release<br/>0.11.1"])
  L -->|"just release-minor"| A["0.11.2<br/>fixes only"]
  L -->|"just release"| N["0.12.0<br/>new features"]
  L -->|"just release-major"| C["1.0.0<br/>a major change"]
  classDef main fill:#0b5d4d,stroke:#0b5d4d,color:#ffffff
  class A,N,C main
```

`CHANGELOG.md` must already have a section for that version, such as `### v0.11.2 (UNRELEASED)`. If it doesn't, the command stops, which also catches a wrong choice of command. `debian/changelog` needs an entry for it too.

## Writing the changelog

The changelog is for people, not a copy of the commits. Each version has one short section:

```
A fix release, recommended for everyone.

- **Logs and sessions:** each user has a private log file and private session records.
- **`path`:** wildcards leave out the symbolic links that do not belong to root.

**Before upgrading**

- If you created the log directory yourself, run `chmod 3770 /var/log/lshell`.
```

- **First, what changed:** one line per theme, which starts with its name and groups all the related changes. Say what is different now, in plain words.
- **Then, breaking changes:** what can stop an existing setup from working, one line each, under a "Breaking changes" heading. This list is complete, even for rare cases.
- **Last, before upgrading:** the steps that users or admins need to follow, and what they need to know.

Leave out a heading that has nothing under it.

Do not write one entry per change. Leave out internal work, and group small fixes in one line.

## What happens when you run it?

The three commands follow the same steps. You answer two questions, and the rest happens on GitHub: the command does not wait for it.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 380}}}%%
flowchart TD
  A["just release-minor"] --> C["Checks: main is up to date, your work is committed,<br/>the changelog section is ready"]
  C -->|not ready| X["Stops<br/>nothing has changed"]
  C -->|ready| Q1(["You read the commits and the changelog.<br/>Is the changelog complete?"])
  Q1 -->|N| X
  Q1 -->|y| Q2(["You confirm.<br/>Commit, push, and publish if the tests pass?"])
  Q2 -->|N| X
  Q2 -->|y| E["Replaces UNRELEASED with today's date,<br/>sets the version, commits and pushes main"]
  E --> T["GitHub Actions<br/>runs the tests"]
  T -->|they fail| Y["Nothing is published"]
  T -->|they pass| G["GitHub Actions<br/>pushes the tag 0.11.2"]
  G --> P["GitHub Actions<br/>publishes on PyPI"]
  G --> H["GitHub Actions<br/>creates the GitHub release<br/>with the changelog"]
  classDef main fill:#0b5d4d,stroke:#0b5d4d,color:#ffffff
  classDef you fill:#f2c14e,stroke:#8a6200,color:#171513
  classDef stop fill:#c8371e,stroke:#c8371e,color:#ffffff
  class Q1,Q2 you
  class X,Y stop
  class G,P,H main
```

Yellow is your decision, red stops, green is public.

The second question is your last one: after a "y", passing tests are enough to publish. If they fail, GitHub sends you an email:

- If a test failed at random, run the failed jobs again on GitHub. The version is published when they pass.
- Otherwise, push the fix to `main`. The version is published once the tests of the fix pass.

A version number can't be used twice on PyPI, so a mistake found later needs a new version.

## After each release

No command does this step. Merge `main` back into `pre-release`, so that it gets the release date, the version and any urgent fix:

```
git checkout pre-release
git pull
git merge main
git push
```

If the version conflicts because `pre-release` is already on the next one, keep the version of `pre-release`.
