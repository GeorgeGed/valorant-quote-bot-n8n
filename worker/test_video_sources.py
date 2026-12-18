"""config/video_sources.json is the ONE list both halves of the desk read (13 Nov 2026)."""
import json

import video_sources as vs


def test_folders_keep_bare_youtube_handles_and_prefix_other_platforms():
    assert vs.folder_for("youtube", "@ValoCook") == "ValoCook"
    assert vs.folder_for("twitchclips", "GoFNS") == "twitchclips-gofns"
    assert vs.folder_for("tiktok", "@some.handle") == "tiktok-some.handle"


def test_load_reads_owners_and_skips_disabled_and_unknown_platforms(tmp_path, monkeypatch):
    f = tmp_path / "s.json"
    f.write_text(json.dumps({"sources": [
        {"platform": "youtube", "handle": "TenZ", "owner": "TenZ"},
        {"platform": "youtube", "handle": "Old", "disabled": True},
        {"platform": "myspace", "handle": "x"},
        {"platform": "twitchclips", "handle": "gofns", "owner": "FNS"},
    ]}))
    rows = vs.load(f)
    assert [r["folder"] for r in rows] == ["TenZ", "twitchclips-gofns"]
    monkeypatch.setattr(vs, "CONFIG", f)
    monkeypatch.delenv("VQD_CLIP_CHANNELS", raising=False)
    assert vs.folders() == ["TenZ", "twitchclips-gofns"]
    assert vs.owners() == {"TenZ": "TenZ", "twitchclips-gofns": "FNS"}


def test_the_job_env_still_overrides_the_folder_list(monkeypatch):
    monkeypatch.setenv("VQD_CLIP_CHANNELS", "A, B")
    assert vs.folders() == ["A", "B"]


def test_the_repo_config_parses_and_keeps_the_original_four():
    folders = [r["folder"] for r in vs.load()]
    for old in ("AloneVal", "ValoCook", "newsval", "alotalksesports"):
        assert old in folders


def test_the_cloud_reads_the_list_the_mac_uploaded(tmp_path, monkeypatch):
    (tmp_path / "_sources.json").write_text(json.dumps({"sources": [
        {"platform": "youtube", "handle": "FromTheMac"}]}))
    monkeypatch.delenv("VQD_VIDEO_SOURCES_FILE", raising=False)
    monkeypatch.delenv("VQD_CLIP_CHANNELS", raising=False)
    monkeypatch.setenv("VQD_YOUTUBE_INBOX", str(tmp_path))
    assert vs.folders() == ["FromTheMac"]


def test_a_panel_source_is_listed_as_one(tmp_path, monkeypatch):
    """Sentinels, 18 Dec 2026: a team podcast is never attributed from its titles."""
    import json
    import video_sources
    cfg = tmp_path / "sources.json"
    cfg.write_text(json.dumps({"sources": [
        {"platform": "youtube", "handle": "AloneVal"},
        {"platform": "youtube", "handle": "Sentinels", "panel": True}]}))
    monkeypatch.setenv("VQD_VIDEO_SOURCES_FILE", str(cfg))
    assert video_sources.panels() == {"Sentinels"}
    assert video_sources.folders() == ["AloneVal", "Sentinels"]
