# Codex

`upstream-read.rules` is a managed user rule file under `$CODEX_HOME/rules/`
for repository, release, issue, and pull/merge request lookups. The rules apply
to local Codex sessions that load user rules.

For REST lookups such as commits or version comparisons, use these argument
orders and quote endpoints containing query parameters.

```sh
gh api --hostname github.com --method GET -- 'repos/OWNER/REPO/compare/OLD...NEW'
glab api --hostname gitlab.archlinux.org --method GET -- 'projects/archlinux%2Fpackaging%2Fpackages%2Fpacman/releases'
```

The GitLab rule also covers `gitlab.com` and `gitlab.freedesktop.org`. The `--`
ends flag parsing, so the endpoint can vary while the HTTP method stays fixed.
The installed file is loaded at Codex startup.
