import re
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlsplit


def markdown(path):
    text = path.read_text(encoding="utf-8")
    return re.sub(r"^ *(`{3,}|~{3,})[^\n]*\n.*?^ *\1[^\n]*$", "", text, flags=re.M | re.S)


def anchors(text):
    result = set(re.findall(r'<a\s+(?:id|name)="([^"]+)"', text))
    counts = {}
    for heading in re.findall(r"^#{1,6} +(.*?) *#* *$", text, re.M):
        slug = re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        count = counts.get(slug, 0)
        counts[slug] = count + 1
        result.add(f"{slug}-{count}" if count else slug)
    return result


def main():
    files = subprocess.check_output(["git", "ls-files", "-z", "--", "*.md"])
    errors = []
    checked = 0
    for filename in files.decode().split("\0")[:-1]:
        path = Path(filename)
        for link in re.findall(r"\]\(([^)\s]+)\)", markdown(path)):
            url = urlsplit(link)
            if url.scheme or url.netloc:
                continue
            link_path = unquote(url.path)
            if link_path.startswith("/"):
                target = Path(link_path.lstrip("/"))
            else:
                target = path.parent / link_path if link_path else path
            if not target.exists():
                errors.append(f"{path}: missing target {link}")
            elif url.fragment and target.suffix == ".md" and unquote(url.fragment) not in anchors(markdown(target)):
                errors.append(f"{path}: missing anchor {link}")
            checked += 1

    if errors:
        raise SystemExit("\n".join(errors))
    print(f"Checked {checked} local Markdown links and anchors.")


if __name__ == "__main__":
    main()
