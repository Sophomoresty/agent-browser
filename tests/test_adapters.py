"""Unit tests for adapter registry and generic adapters — no Chrome needed."""
import pytest
from agent_browser.adapters.registry import AdapterRegistry
from agent_browser.adapters.base import AdapterBase, AuthMode


class TestRegistryDiscover:
    def test_discovers_adapters(self):
        r = AdapterRegistry()
        r.discover()
        assert len(r._adapters) >= 25

    def test_includes_generic(self):
        r = AdapterRegistry()
        r.discover()
        names = list(r._adapters.keys())
        assert "genericarticle" in names
        assert "genericform" in names

    def test_includes_site_specific(self):
        r = AdapterRegistry()
        r.discover()
        assert "douyin" in r._adapters
        assert "bilibili" in r._adapters
        assert "youtube" in r._adapters


class TestRegistryMatchUrl:
    def setup_method(self):
        self.r = AdapterRegistry()
        self.r.discover()

    def test_douyin_match(self):
        match = self.r.match_url("https://www.douyin.com/video/123")
        assert match is not None
        assert "douyin" in match.__name__.lower()

    def test_github_match(self):
        match = self.r.match_url("https://github.com/user/repo")
        assert match is not None
        assert "github" in match.__name__.lower()

    def test_bilibili_match(self):
        match = self.r.match_url("https://www.bilibili.com/video/BV123")
        assert match is not None
        assert "bilibili" in match.__name__.lower()

    def test_specificity_over_generic(self):
        match = self.r.match_url("https://www.zhihu.com/question/123")
        assert match is not None
        assert "generic" not in match.__name__.lower()

    def test_unknown_falls_to_generic(self):
        match = self.r.match_url("https://random-unknown-site.xyz/page")
        assert match is not None
        assert "generic" in match.__name__.lower()


class TestRegistryGet:
    def test_get_by_name(self):
        r = AdapterRegistry()
        r.discover()
        assert r.get("douyin") is not None
        assert r.get("nonexistent") is None


class TestGenericFormAdapter:
    def setup_method(self):
        from agent_browser.adapters.generic import GenericFormAdapter
        self.adapter = GenericFormAdapter()

    def test_actions(self):
        actions = self.adapter.actions
        assert "detect" in actions
        assert "fill" in actions
        assert "submit" in actions

    def test_auth_mode(self):
        assert self.adapter.auth_mode == AuthMode.COOKIE

    def test_tier(self):
        assert self.adapter.tier == 1
