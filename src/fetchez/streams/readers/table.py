#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
fetchez.streams.readers.table
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Generic, chunked reading of delimited text (CSV, XYZ, ...) for Fetchez.

A table-stream yields dictionaries of up to ``chunk_size`` rows: one NumPy array
per column, and the numbers of the rows.

The same TableContext instance is attached to every chunk from a file.
It contains metadata, not an open file or a second row store.

:copyright: (c) 2016 - 2026 Regents of the University of Colorado
:license: MIT, see LICENSE for more details.
"""

import csv
import logging
import re
from collections import Counter
from itertools import chain, islice
from numbers import Integral

import numpy as np

from .base import BaseReader

logger = logging.getLogger(__name__)

TEXT = np.dtype(object)
INTEGER = re.compile(r"[+-]?\d+")
NUMBER = re.compile(
    r"[+-]?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?|[+-]?inf(inity)?|nan", re.IGNORECASE
)
# A code such as "00123", which would lose its zeros as a number.
CODE = re.compile(r"[+-]?0\d+")


class TableContext:
    """File-level metadata shared by all chunks in one table stream.

    ``fields`` has the names of all columns and the types found in the first
    rows. ``metadata`` is available for extensions.
    """

    def __init__(self, source, fields, delimiter, header, metadata=None):
        self.source = source
        self.fields = dict(fields)
        self.delimiter = delimiter
        self.header = header
        self.metadata = dict(metadata or {})


class TableReader(BaseReader):
    """Read delimited text into generic chunk dictionaries.

    Args:
        path: A text file with one row per line.
        delimiter: Character between the values, or ``" "`` for any run of
            whitespace. Found from the first rows by default.
        header: Whether the first row has the names of the columns. By default
            it has if none of its values is a number.
        names: Names of the columns, in place of those in the file. A column
            without a name is ``field_1``, ``field_2``, ... by its position.
        skip_rows: Number of lines to skip at the start of the file.
        comment: Rows that start with this text are skipped.
        encoding: Encoding of the file.
        columns: Names or positions (from 0) of the columns to read; all by default.
        dtypes: NumPy types by column name, in place of the ones that are found.
        missing: Texts that mean "no value", besides an empty one.
        x, y: Name or position of the columns with the coordinates.
        chunk_size: Largest number of rows in one chunk.
        region: Read only the rows with their ``x`` and ``y`` in it. A region
            without a CRS is in EPSG:4326.
        src_srs: CRS of the coordinates. EPSG:4326 is assumed for the region
            if there is none.
    """

    name = "delimited"
    meta_category = "tabular"
    meta_produces = "table-stream"
    meta_desc = "Read delimited text (CSV, XYZ) as chunked columns."
    SAMPLE_ROWS = 1000

    def __init__(
        self,
        path,
        delimiter=None,
        header=None,
        names=None,
        skip_rows=0,
        comment="#",
        encoding="utf-8-sig",
        columns=None,
        dtypes=None,
        missing=(),
        x=None,
        y=None,
        chunk_size=50_000,
        region=None,
        src_srs=None,
        **kwargs,
    ):
        super().__init__(path, region=region, src_srs=src_srs, **kwargs)
        if (
            not isinstance(chunk_size, Integral)
            or isinstance(chunk_size, bool)
            or chunk_size < 1
        ):
            raise ValueError("chunk_size must be a positive integer")

        for option, value in {"columns": columns, "names": names}.items():
            if isinstance(value, str):
                raise ValueError(f"{option} must be a list")

        if (x is None) != (y is None):
            raise ValueError("x and y must be given together")

        self.dtypes = {name: np.dtype(value) for name, value in (dtypes or {}).items()}
        for name, dtype in self.dtypes.items():
            if dtype.kind not in "iufMOU":
                raise ValueError(f"Unsupported type for column {name!r}: {dtype}")

        self.delimiter = delimiter
        self.header = header
        self.names = list(names or [])
        self.skip_rows = skip_rows
        self.comment = comment
        self.encoding = encoding
        self.columns = list(columns) if columns is not None else None
        if isinstance(missing, (str, int, float)):
            missing = [missing]
        self.missing = {str(text) for text in missing}
        self.x = x
        self.y = y
        self.chunk_size = int(chunk_size)
        self._context = None

    def _open(self):
        """The file after its skipped lines."""
        file = open(self.path, encoding=self.encoding, newline="")
        for _ in range(self.skip_rows):
            file.readline()
        return file

    def _split(self, lines, delimiter):
        """Rows of values, without blank rows and comments."""
        if delimiter == " ":
            rows = (line.split() for line in lines)
        else:
            rows = csv.reader(lines, delimiter=delimiter, skipinitialspace=True)

        for row in rows:
            if not row or (len(row) == 1 and not row[0].strip()):
                continue
            if self.comment and row[0].lstrip().startswith(self.comment):
                continue
            yield row

    def _find_delimiter(self):
        with self._open() as file:
            lines = [line for line in islice(file, self.SAMPLE_ROWS) if line.strip()]

        # The comma is last: it can also be in a text or in a decimal number.
        for delimiter in ("\t", ";", "|", ",", " "):
            lengths = Counter(len(row) for row in self._split(lines, delimiter))
            if lengths:
                length, count = lengths.most_common(1)[0]
                if length > 1 and count > lengths.total() / 2:
                    return delimiter
        return ","

    def read_context(self):
        """Return the file's metadata from its first rows."""
        if self._context is None:
            delimiter = self.delimiter or self._find_delimiter()
            with self._open() as file:
                sample = list(islice(self._split(file, delimiter), self.SAMPLE_ROWS))

            header = self.header
            if header is None:
                header = bool(sample) and not any(
                    NUMBER.fullmatch(value.strip()) for value in sample[0]
                )

            names = [value.strip() for value in sample.pop(0)] if header else []
            if not names and sample:
                names = [""] * Counter(map(len, sample)).most_common(1)[0][0]
            names[: len(self.names)] = self.names
            self._context = TableContext(
                str(self.path),
                self._find_types(self._unique(names), sample),
                delimiter,
                header,
            )
        return self._context

    @staticmethod
    def _unique(names):
        """The names, each once, and one for each column without."""
        unique = []
        for position, name in enumerate(names, 1):
            name = name or f"field_{position}"
            while name in unique:
                name = f"{name}_{position}"
            unique.append(name)
        return unique

    def _find_types(self, names, sample):
        fields = {}
        for position, name in enumerate(names):
            values = [row[position].strip() for row in sample if position < len(row)]
            values = [value for value in values if value and value not in self.missing]
            dtype = TEXT
            if not values or any(CODE.fullmatch(value) for value in values):
                pass
            elif all(INTEGER.fullmatch(value) for value in values):
                if all(abs(int(value)) < 2**63 for value in values):
                    dtype = np.dtype("int64")
            elif all(NUMBER.fullmatch(value) for value in values):
                dtype = np.dtype("float64")
            fields[name] = self.dtypes.get(name, dtype)
        return fields

    def _position(self, column, names):
        """Position of a column that is given by its name or its position."""
        if column in names:
            return names.index(column)
        if isinstance(column, Integral) and 0 <= column < len(names):
            return int(column)
        raise ValueError(f"No such column in {self.path}: {column!r}; found: {names}")

    def _read_numbers(self, lines, context):
        """Arrays of all columns, or None unless every value is a plain number.

        NumPy reads a table of numbers about seven times as fast as ``csv``.
        """
        dtypes = list(context.fields.values())
        if self.missing or any(dtype.kind not in "iuf" for dtype in dtypes):
            return None
        if not any(line.strip() for line in lines):
            return None  # NumPy would warn.

        delimiter = None if context.delimiter == " " else context.delimiter
        try:
            table = np.loadtxt(lines, delimiter=delimiter, comments=None, ndmin=2)
        except ValueError:
            return None  # A comment, or a missing, quoted or malformed value.
        if table.shape[1] != len(dtypes):
            return None

        arrays = {}
        for position, dtype in enumerate(dtypes):
            column = table[:, position]
            with np.errstate(invalid="ignore"):
                arrays[position] = column.astype(dtype)
            if (
                dtype.kind != "f"
                and not ((np.abs(column) < 2**53) & (arrays[position] == column)).all()
            ):
                return None  # Not an integer, or too large for a float to be exact.
        return arrays

    @staticmethod
    def _even_out(rows, length):
        """Give all rows the same length, and return how many had another one."""
        uneven = 0
        if set(map(len, rows)) != {length}:
            for index, row in enumerate(rows):
                # An empty value at the end is only a delimiter too many.
                uneven += len(row) < length or any(row[length:])
                rows[index] = row[:length] + [""] * (length - len(row))
        return uneven

    def _convert(self, values, dtype):
        """An array of the values, and the number of those that are malformed.

        A missing or malformed value is None, NaN or NaT; integers become floats
        when there is one.
        """
        if dtype.kind not in "OU" and not self.missing:
            try:
                return np.array(values, dtype=dtype), 0
            except (ValueError, OverflowError):
                pass  # An empty or malformed value: they are read one by one.

        values = [
            None if value.strip() in self.missing or not value.strip() else value
            for value in values
        ]
        if dtype.kind in "OU":
            array = np.empty(len(values), dtype=object)
            array[:] = values
            return array, 0

        try:
            return np.array(values, dtype=dtype), 0
        except (TypeError, ValueError, OverflowError):
            pass

        if dtype.kind in "iu":
            dtype = np.dtype("float64")
        array = np.full(len(values), "NaT" if dtype.kind == "M" else np.nan, dtype)
        malformed = 0
        for index, value in enumerate(values):
            if value is not None:
                try:
                    array[index] = value
                except ValueError:
                    malformed += 1
        return array, malformed

    def _bbox(self):
        """Bounds of the region in the horizontal CRS of the coordinates."""
        if self.region is None:
            return None

        if self.x is None:
            logger.warning(
                "%s is not cropped to the region: x and y don't name its coordinates.",
                self.path,
            )
            return None

        srs = str(self.get_srs() or "EPSG:4326")
        # A vertical suffix, as in "EPSG:4326+mllw", need not be one that PROJ knows.
        if "+" in srs and not srs.startswith("+") and "[" not in srs:
            srs = srs.split("+")[0]
        return self.region.copy().warp(srs, default="EPSG:4326").to_bbox()

    def _read_chunks(self):
        context = self.read_context()
        names = list(context.fields)
        if not names:
            return

        for name in self.dtypes:
            self._position(name, names)

        if self.columns is None:
            selected = list(range(len(names)))
        else:
            selected = [self._position(column, names) for column in self.columns]

        crs = self.get_srs()
        bbox = self._bbox()
        located = []
        if bbox is not None:
            located = [self._position(column, names) for column in (self.x, self.y)]

        malformed = uneven = start = 0
        with self._open() as file:
            if context.header:
                next(self._split(file, context.delimiter), None)

            while lines := list(islice(file, self.chunk_size)):
                arrays = self._read_numbers(lines, context)
                if arrays is not None:
                    count = len(arrays[0])
                else:
                    # As many rows take at least as many lines, so none is left over.
                    rows = self._split(chain(lines, file), context.delimiter)
                    chunk = list(islice(rows, self.chunk_size))
                    if not chunk:
                        continue
                    count = len(chunk)
                    uneven += self._even_out(chunk, len(names))
                    columns = list(zip(*chunk, strict=True))
                    arrays = {}
                    for position in {*selected, *located}:
                        dtype = context.fields[names[position]]
                        if position in located and dtype.kind not in "iuf":
                            dtype = np.dtype("float64")
                        arrays[position], bad = self._convert(columns[position], dtype)
                        malformed += bad

                fields = {names[position]: arrays[position] for position in selected}
                numbers = np.arange(start, start + count)
                start += count
                if bbox is not None:
                    x, y = (arrays[position] for position in located)
                    inside = (x >= bbox[0]) & (x <= bbox[2])
                    inside &= (y >= bbox[1]) & (y <= bbox[3])
                    fields = {name: array[inside] for name, array in fields.items()}
                    numbers = numbers[inside]

                if len(numbers):
                    yield {
                        "context": context,
                        "fields": fields,
                        "rows": numbers,
                        "crs": crs,
                    }

        if malformed or uneven:
            logger.warning(
                "%s: %d malformed values are read as missing, and %d rows have too "
                "few or too many values.",
                self.path,
                malformed,
                uneven,
            )
