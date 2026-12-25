import json
from pathlib import Path

from edgelab.web.tail import JsonlTail


def write(directory: Path, text: str) -> Path:
    path = directory / "rows.jsonl"
    path.write_text(text)
    return path


def drain(tail: JsonlTail):
    while tail.behind:
        yield tail.read()


def test_a_half_written_line_waits_for_its_end(tmp_path):
    path = write(tmp_path, '{"a":1}\n{"a":')
    tail = JsonlTail(path)
    assert tail.read() == [{"a": 1}]
    assert tail.read() == []
    with path.open("a") as stream:
        stream.write("2}\n")
    assert tail.read() == [{"a": 2}]


def test_a_large_file_is_read_in_bounded_pieces(tmp_path):
    rows = "".join(json.dumps({"number": n}) + "\n" for n in range(1000))
    tail = JsonlTail(write(tmp_path, rows), chunk_bytes=4096)
    first = tail.read()
    assert 0 < len(first) < 1000 and tail.behind
    rest = [row for piece in drain(tail) for row in piece]
    assert [row["number"] for row in first + rest] == list(range(1000))


def test_a_missing_file_is_empty_and_a_bad_line_is_counted(tmp_path):
    missing = JsonlTail(tmp_path / "none.jsonl")
    assert (missing.read(), missing.behind) == ([], False)
    tail = JsonlTail(write(tmp_path, 'nonsense\n[1]\n\n{"a":1}\n'))
    assert tail.read() == [{"a": 1}]
    assert tail.rejected == 2


def test_a_replaced_or_shortened_file_is_read_from_the_start(tmp_path):
    path = write(tmp_path, '{"a":1}\n{"a":2}\n')
    tail = JsonlTail(path)
    assert len(tail.read()) == 2
    path.write_text('{"b":3}\n')
    assert tail.read() == [{"b": 3}]
    # The same length or more, but another file.
    other = tmp_path / "other"
    other.write_text('{"c":4}\n{"c":5}\n')
    other.replace(path)
    assert tail.read() == [{"c": 4}, {"c": 5}]


def test_a_line_longer_than_a_piece_is_read_whole(tmp_path):
    long = {"text": "x" * 10_000}
    tail = JsonlTail(write(tmp_path, json.dumps(long) + '\n{"a":1}\n'), chunk_bytes=64)
    assert tail.read()[0] == long
    assert [row for piece in drain(tail) for row in piece] == [{"a": 1}]


def test_an_unfinished_long_line_is_not_reported_as_more_to_read(tmp_path):
    tail = JsonlTail(write(tmp_path, "x" * 1000), chunk_bytes=64)
    assert (tail.read(), tail.behind) == ([], False)
