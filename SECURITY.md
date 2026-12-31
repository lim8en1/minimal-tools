# Security Policy

## Reporting a vulnerability

Please do not open a public issue for security problems. Use GitHub's private
reporting instead: the **Security** tab of this repository, then
**Report a vulnerability**.

Include the tool and the commit, reproduction steps, and the impact you
expect. This is a single-maintainer project; expect an initial response within
about a week.

A problem in minimal itself -- its server, its permission rules, its bundled
presets such as `review-node` -- belongs to
[minimal's security policy](https://github.com/lim8en1/minimal/security).

## Scope

The tools run minimal agents unattended (`minimal run`), with presets they
install into minimal's config directory. Those presets are read-only by
design -- the permission block of minimal's read-only `review-node`: read tools
and bash denied outside the reviewed project (the temp dir aside), bash limited
to `pwd` and read-only `git` with git's external-program options denied, and a
headless run denying every permission that would ask. One limit, shared with
`review-node`: helpers a repository configures for itself (`core.fsmonitor`,
external diff and textconv drivers in its `.git/config`) can still run when
git does -- review an untrusted repository in an isolated environment. In scope: a
shipped preset that lets an agent write,
run other programs or read outside the reviewed directory; a tool passing
untrusted text (a request, a planner's or reviewer's output) to a shell or a
file path unsafely; a tool writing outside the paths it documents (for
minimal-review, `.minimal/code-reviews/` and `-o`); and credentials or private
code leaking into reports or logs. Out of scope: behaviour that needs the user
to edit the installed presets or minimal's permission configuration to be less
strict.
