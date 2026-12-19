"""Bounded, text-only reader for public investor records. Invoked with isolated Python."""
import io
import sys
from zipfile import ZipFile

LIMIT = 4_000_000


def read_text(raw):
    if not raw or len(raw) > LIMIT:
        raise ValueError("Invalid document size")
    if raw.startswith(b"%PDF-"):
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(raw))
        pages = []
        heading = None
        for page in reader.pages[:8]:
            lines = page.extract_text().splitlines()
            if lines and not pages:
                if "投资者关系活动记录表" in lines[0]:
                    heading = lines[0]
            elif lines and lines[0] == heading:
                lines.pop(0)
            # Standalone page numbers can otherwise join financial figures across pages.
            if lines and lines[0].strip() == str(len(pages) + 1):
                lines.pop(0)
            if lines and lines[-1].strip() == str(len(pages) + 1):
                lines.pop()
            pages.append("\n".join(lines))
        return "\n".join(pages)
    if raw.startswith(b"PK\x03\x04"):
        from lxml import etree
        with ZipFile(io.BytesIO(raw)) as doc:
            with doc.open("word/document.xml") as stream:
                xml = stream.read(LIMIT + 1)
        if len(xml) > LIMIT or b"<!DOCTYPE" in xml:
            raise ValueError("Invalid document XML")
        tree = etree.fromstring(xml, etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))
        return "\n".join("".join(t.text or "" for t in p.iterfind(".//{*}t")) for p in tree.iterfind(".//{*}p"))
    raise ValueError("Unknown document format")


if __name__ == "__main__":
    if sys.platform.startswith("linux"):
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2,) * 2)
        resource.setrlimit(resource.RLIMIT_CPU, (4, 4))
    value = read_text(sys.stdin.buffer.read(LIMIT + 1))
    sys.stdout.buffer.write(value[:24000].encode("utf-8"))
