"""Bounded, cancellable pages over the current scan, including lazy subtrees."""

from dataclasses import dataclass
from pathlib import Path

from luma.storage.policy import SYSTEM_DATA, Category, Reason, Risk
from luma.storage.scan import Cancel, Inventory

PAGE = 100
MAX_SELECTION = 250
ORDER = {"Size": "bytes DESC", "Date": "modified DESC", "Type": "extension(name), name COLLATE NOCASE"}


@dataclass(frozen=True)
class File:
    key: int
    path: Path
    category: Category
    size: int
    allocated: int | None
    modified: int
    risk: Risk
    reason: Reason
    inode: int
    changed: int
    digest: str = ""

    @property
    def eligible(self) -> bool:
        return self.risk in (Risk.SAFE, Risk.REVIEW)


@dataclass(frozen=True)
class Folder:
    key: int
    path: Path
    first: int
    last: int
    allocated: int


@dataclass(frozen=True)
class Issue:
    path: Path
    message: str


Row = File | Folder | Issue
FIELDS = """f.rowid, d.path, f.name, f.kind, f.size, f.bytes, f.modified, f.risk, f.reason,
            f.inode, f.changed, (SELECT digest FROM copies WHERE file=f.rowid)"""


def file_row(row: tuple) -> File:
    key, parent, name, kind, size, amount, modified, risk, reason, inode, changed, digest = row
    return File(key, Path(parent) / name, Category(kind), size, amount, modified, Risk(risk), Reason(reason),
                int(inode or 0), changed or 0, digest or "")


@dataclass(frozen=True)
class Query:
    mode: str = "all"
    search: str = ""
    order: str = "Size"
    minimum: int = 0

    def conditions(self) -> tuple[str, list]:
        clauses = ["1"]
        values: list = []
        if self.mode.startswith("category:"):
            clauses.append("kind=?")
            values.append(int(self.mode.split(":")[1]))
        elif self.mode == "system":
            clauses.append("kind IN (" + ",".join(str(int(k)) for k in SYSTEM_DATA) + ")")
        elif self.mode == "models":
            clauses.append(f"kind={int(Category.MODELS)}")
        elif self.mode == "installers":
            clauses.append(f"reason={int(Reason.INSTALLER)}")
        elif self.mode == "cleanup":
            clauses.append(f"risk={int(Risk.SAFE)}")
        elif self.mode == "review":
            clauses.append("reason BETWEEN ? AND ?")
            values.extend((Reason.INSTALLER, Reason.MODEL))
        elif self.mode == "duplicates":
            clauses.append("f.rowid IN (SELECT file FROM copies)")
        if self.minimum:
            clauses.append("size>?")
            values.append(self.minimum)
        if self.search:
            clauses.append("instr(fold(d.path || '/' || name),?)>0")
            values.append(self.search.casefold())
        return " AND ".join(clauses), values

    def page(self, scan: Inventory, cancel: Cancel, *, tree: bool = False, parent: Folder | None = None,
             offset: int = 0, select: bool = False, include_excluded: bool = False) -> list[Row]:
        db = scan.db
        db.set_progress_handler(lambda: int(cancel()), 2000)
        db.create_function("extension", 1, lambda s: Path(s).suffix.casefold())
        db.create_function("fold", 1, str.casefold)
        try:
            if self.mode == "issues":
                return [Issue(Path(p), message) for p, message in db.execute(
                    "SELECT path,message FROM issues WHERE instr(fold(path),?) LIMIT ? OFFSET ?",
                    (self.search.casefold(), PAGE + 1, offset))]
            condition, values = self.conditions()
            result: list[Row] = []
            if tree and not select:
                # A DFS gives each folder a contiguous interval of file rowids.
                # Each file is visited at most once per tree level.
                parent_id = parent.key if parent else 0
                folders = db.execute(f"""
                    SELECT sub.id,sub.path,sub.first,sub.last,SUM(COALESCE(bytes,0)) AS amount
                    FROM dirs sub CROSS JOIN files f JOIN dirs d ON d.id=f.folder
                    WHERE sub.parent=? AND f.rowid BETWEEN sub.first AND sub.last AND {condition}
                    GROUP BY sub.id ORDER BY amount DESC,sub.id LIMIT ? OFFSET ?
                """, (parent_id, *values, PAGE + 1, offset))
                result.extend(Folder(row[0], Path(row[1]), row[2], row[3], row[4]) for row in folders)
                if len(result) > PAGE:
                    return result
                condition += " AND folder=?"
                values.append(parent_id)
                if offset:
                    before = db.execute(f"""
                        SELECT COUNT(*) FROM dirs sub WHERE sub.parent=? AND EXISTS (
                          SELECT 1 FROM files f JOIN dirs d ON d.id=f.folder
                          WHERE f.rowid BETWEEN sub.first AND sub.last AND {self.conditions()[0]})
                    """, (parent_id, *values[:-1])).fetchone()[0]
                    offset = max(0, offset - before)
            if select and parent:
                condition += " AND f.rowid BETWEEN ? AND ?"
                values.extend((parent.first, parent.last))
                if not include_excluded:
                    condition += " AND risk IN (?,?)"
                    values.extend((Risk.SAFE, Risk.REVIEW))
            order = ORDER[self.order]
            limit = MAX_SELECTION + 1 if select else PAGE + 1 - len(result)
            rows = db.execute(f"""
                SELECT {FIELDS} FROM files f JOIN dirs d ON d.id=f.folder WHERE {condition}
                ORDER BY {order}, f.rowid LIMIT ? OFFSET ?
            """, (*values, limit, offset))
            result.extend(file_row(row) for row in rows)
            return result
        finally:
            db.set_progress_handler(None, 0)
