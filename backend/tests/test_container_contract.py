"""Static security and packaging contracts for the production image."""

from pathlib import Path

from filestead_sign.core import signature_render


def test_signature_fonts_are_declared_as_package_data():
    """The image installs a wheel, not the source tree.

    Without the package-data entry the fonts are simply absent inside the
    container: the app still starts and every typed signature quietly comes
    out in the fallback typeface, which no other test would notice.
    """
    pyproject = (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")

    assert "[tool.setuptools.package-data]" in pyproject
    assert 'filestead_sign = ["fonts/*.ttf"' in pyproject
    for style in signature_render.available_styles():
        assert (signature_render.FONT_DIR / style.file).is_file()
        # OFL requires the licence to travel with the font.
        assert (signature_render.FONT_DIR / f"{Path(style.file).stem}.LICENSE.txt").is_file()


def test_runtime_data_is_private_and_application_code_stays_root_owned():
    dockerfile = Path(__file__).parents[2] / "Dockerfile"
    contents = dockerfile.read_text(encoding="utf-8")

    assert "chmod 0700 /data" in contents
    assert "chown -R filestead_sign:filestead_sign /data" in contents
    assert "chown -R filestead_sign:filestead_sign /app" not in contents
