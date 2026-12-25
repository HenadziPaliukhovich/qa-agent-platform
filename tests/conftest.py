import pytest

from backend.shared import resilience


class FakeDb:
    """Stands in for psycopg.connect: records statements and answers by SQL fragment."""

    def __init__(self):
        self.statements: list[tuple[str, tuple]] = []
        self.answers: list[tuple[str, list]] = []
        self.rowcount = 1
        self._rows: list = []

    def answer(self, fragment: str, *row_sets: list) -> None:
        """Return row_sets one after another for matching statements; the last one repeats."""
        self.answers.append((fragment, list(row_sets)))

    def executed(self, fragment: str) -> list[tuple]:
        return [params for sql, params in self.statements if fragment in sql]

    def __call__(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return self

    def commit(self):
        pass

    def execute(self, sql, params=()):
        sql = " ".join(sql.split())
        self.statements.append((sql, params))
        self._rows = []
        for fragment, row_sets in self.answers:
            if fragment in sql:
                self._rows = row_sets.pop(0) if len(row_sets) > 1 else row_sets[0]
                break

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


@pytest.fixture
def db():
    return FakeDb()


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch):
    resilience.OLLAMA_BREAKER.reset()
    monkeypatch.setattr(resilience.time, "sleep", lambda _: None)
