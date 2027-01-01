"""The pages in docs/ are current, and every link inside the site leads somewhere."""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]
DOCS = ROOT / "docs"


def test_pages_are_built_from_the_current_source():
    done = subprocess.run([sys.executable, ROOT / "site/build.py", "--check"], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_links_inside_the_site_resolve():
    for page in DOCS.rglob("*.html"):
        text = page.read_text()
        assert "{{" not in text and " || " not in text, page
        for target in re.findall(r'(?:href|src)="([^"]+)"', text):
            path, _, anchor = target.partition("#")
            if "://" in path:
                continue
            path = path.split("?")[0]
            file = DOCS / path[1:] if path else page
            if file.is_dir():
                file /= "index.html"
            assert file.exists(), (page, target)
            assert not anchor or f'id="{anchor}"' in file.read_text(), (page, target)
    for icon in re.findall(r"url\((/[^)]+)\)", (DOCS / "site.css").read_text()):
        assert (DOCS / icon[1:]).exists(), icon
