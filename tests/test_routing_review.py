from scripts import routing_review


def test_routing_preflight_requires_registered_addin(monkeypatch, tmp_path):
    """Check Routing preflight requires registered addin."""
    typelib = tmp_path / "SWRoutingLib.tlb"
    typelib.write_text("tlb", encoding="utf-8")
    monkeypatch.setattr(routing_review, "discover_installation", lambda _name: {"installed": True, "executable": str(tmp_path / "SLDWORKS.exe")})
    monkeypatch.setattr(routing_review, "_find_typelib", lambda _patterns: typelib)
    monkeypatch.setattr(routing_review, "missing_com_dependencies", lambda: [])
    monkeypatch.setattr(routing_review, "import_com_dependencies", lambda **_kwargs: (object(), None, None))
    monkeypatch.setattr(routing_review, "_type_names", lambda _pythoncom, _path: list(routing_review.ROUTING_INTERFACES))
    monkeypatch.setattr(routing_review, "_native_addin_registration", lambda: [])

    report = routing_review.probe_solidworks_routing()

    assert report["interfaceCoverage"] == 1.0
    assert report["readyForNativeWrite"] is False
    assert report["status"] == "blocked"
    assert report["error_code"] == "routing_addin_or_license_unavailable"
