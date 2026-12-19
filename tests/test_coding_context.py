from webbee.coding_context import WALK_IGNORE_DIRS, build_coding_context


def test_walk_ignore_dirs_has_the_heavy_hitters():
    for d in ("node_modules", "vendor", "dist", "build", "target", "__pycache__"):
        assert d in WALK_IGNORE_DIRS


def test_build_coding_context_prunes_heavy_dirs(tmp_path):
    # W6: the per-turn file-tree walk must not descend node_modules/etc. — on a
    # real repo it's slow and (with the 200-file cap) would fill the snapshot
    # with dependency junk instead of the user's own code.
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x\n")
    nm = tmp_path / "node_modules" / "pkg"
    nm.mkdir(parents=True)
    (nm / "index.js").write_text("y\n")
    tree = build_coding_context(str(tmp_path))["tree"]
    assert "src/a.py" in tree
    assert "node_modules" not in tree


def test_build_coding_context_still_prunes_dotdirs(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x\n")
    hidden = tmp_path / ".secret"
    hidden.mkdir()
    (hidden / "k.txt").write_text("y\n")
    tree = build_coding_context(str(tmp_path))["tree"]
    assert "src/a.py" in tree
    assert ".secret" not in tree


def test_build_coding_context_carries_client_now(tmp_path):
    # I-CODING-TIME-CONTRACT: the brain needs the machine's ACTUAL wall-clock
    # reading (distinct from the user's configured profile timezone) on every
    # snapshot, so it can flag drift instead of blindly trusting one source.
    import re
    ctx = build_coding_context(str(tmp_path))
    assert "client_now" in ctx
    # ISO 8601 with an explicit UTC offset (+HH:MM/-HH:MM or Z) -- the kernel
    # compares this against the configured timezone without re-resolving.
    assert re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$", ctx["client_now"])


def test_the_context_names_the_client_s_system(tmp_path):
    """The kernel writes its probes for the client's system (live 2026-10-25: macOS nc waited ~75 s per dead host)."""
    import platform
    from webbee.coding_context import build_coding_context
    assert build_coding_context(str(tmp_path))["client_os"] == platform.system()


def test_build_coding_context_strips_heavy_contract_arrays_from_repo_profile(tmp_path):
    class _LegacyIntel:
        ready = True

        def repo_profile(self):
            return {
                "repo_key": "rk",
                "content_digest": "a" * 64,
                "file_count": 4,
                "languages": {"python": 4},
                "index_fresh": True,
                "code_map": {"synced": True},
                "test_hint_files": ["pyproject.toml"],
                "endpoint_count": 2,
                "schema_count": 3,
                "contract_evidence_limit": 5000,
                "contract_evidence_complete": True,
                "endpoints": [{"method": "GET", "route": "/health"}],
                "schemas": [{"name": "Health"}],
            }

    ctx = build_coding_context(str(tmp_path), intel=_LegacyIntel())
    rp = ctx["repo_profile"]
    assert rp["file_count"] == 4
    assert rp["languages"] == {"python": 4}
    assert rp["content_digest"] == "a" * 64
    assert rp["endpoint_count"] == 2
    assert rp["schema_count"] == 3
    assert rp["index_fresh"] is True
    assert rp["code_map"] == {"synced": True}
    assert rp["test_hint_files"] == ["pyproject.toml"]
    assert "endpoints" not in rp
    assert "schemas" not in rp
    assert "contract_evidence_limit" not in rp
    assert "contract_evidence_complete" not in rp


def test_build_coding_context_requests_lightweight_repo_profile_from_intel(tmp_path):
    seen_kwargs = []

    class _ModernIntel:
        ready = True

        def repo_profile(self, *, include_contracts=True):
            seen_kwargs.append(include_contracts)
            base = {
                "repo_key": "rk",
                "content_digest": "b" * 64,
                "file_count": 2,
                "languages": {"rust": 2},
                "endpoint_count": 1,
                "schema_count": 1,
            }
            if include_contracts:
                base["endpoints"] = [{"route": "/x"}]
                base["schemas"] = [{"name": "X"}]
            return base

    ctx = build_coding_context(str(tmp_path), intel=_ModernIntel())
    assert seen_kwargs == [False]
    assert "endpoints" not in ctx["repo_profile"]
    assert "schemas" not in ctx["repo_profile"]
    assert ctx["repo_profile"]["endpoint_count"] == 1

