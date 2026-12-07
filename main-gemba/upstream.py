"""Links to upstream issues, RFCs and pull requests."""

import re


# Upstream work enters triage as a link, never a copy, so it keeps its public ID, its visibility and its
# review where it was opened (PRD 82). Each kind names the GitHub paths it may come from.
UPSTREAM_KINDS = {
    "issue": ("upstream issue", ("issues",)),
    "rfc": ("upstream RFC", ("issues", "pull")),
    "pull": ("upstream pull request", ("pull",)),
}
_UPSTREAM_LINK = re.compile(r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/(issues|pull)/[1-9][0-9]{0,8}")


def upstream_link(link, kind):
    """The repository and work source of a GitHub issue, RFC or pull request link, or None when the link does not fit the kind."""
    match = _UPSTREAM_LINK.fullmatch(link)
    if kind not in UPSTREAM_KINDS or not match or match[2] not in UPSTREAM_KINDS[kind][1]:
        return None
    return dict(repo=match[1], source=UPSTREAM_KINDS[kind][0])


def public_id(link):
    """The public ID of a GitHub issue or pull request link, as owner/repo#number."""
    repo, _, number = link.removeprefix("https://github.com/").rsplit("/", 2)
    return f"{repo}#{number}"
