"""Output options are accepted before or after the subcommand; an absent option keeps the earlier value."""

from __future__ import annotations

import pytest

from agent_browser.parser import build_parser


@pytest.mark.parametrize(
    "argv,key,want",
    [
        (["schema", "--max-output", "200"], "max_output", 200),
        (["--max-output", "50", "schema"], "max_output", 50),
        (["--max-output", "50", "schema", "--max-output", "200"], "max_output", 200),
        (["schema", "--jq", ".ok"], "jq", ".ok"),
        (["--jq", ".ok", "schema"], "jq", ".ok"),
        (["schema", "--allow-domains", "a.com,b.com"], "allow_domains", "a.com,b.com"),
        (["schema", "--content-boundaries"], "content_boundaries", True),
    ],
)
def test_output_option_position(argv, key, want):
    assert getattr(build_parser().parse_args(argv), key) == want


def test_unset_options_keep_their_defaults():
    args = build_parser().parse_args(["schema"])
    assert (args.max_output, args.jq, args.content_boundaries, args.allow_domains) == (0, "", False, "")
