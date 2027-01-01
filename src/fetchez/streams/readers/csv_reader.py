#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.streams.readers.csv_reader
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Basic CSV reader to create a generic 'list' stream.

:copyright: (c) 2016 - 2026 Regents of the University of Colorado
:license: MIT, see LICENSE for more details.
"""

import csv
import itertools

from fetchez.utils import int_or, str_or
from .base import BaseReader


class CSVReader(BaseReader):
    name = "csvreader"
    meta_dtype = "csv"
    meta_extensions = ["csv"]
    meta_desc = "Read and stream CSV data as list or dict."
    meta_category = "list-stream"

    def __init__(
        self,
        path,
        newline="",
        encoding="utf-8",
        as_dict=False,
        delimiter=",",
        quotechar=None,
        fields=None,
        skiplines=0,
        **kwargs,
    ):
        super().__init__(path, **kwargs)
        self.newline = newline
        self.encoding = encoding
        self.as_dict = as_dict
        self.delimiter = delimiter
        self.quotechar = quotechar
        self.fields = fields or []
        self.skiplines = skiplines

    def _read_chunks(self):
        fields = [int_or(x) for x in self.fields]
        by_name = None in fields
        if by_name:
            fields = [str_or(x) for x in self.fields]
        options = {"delimiter": self.delimiter}
        if self.quotechar is not None:
            options["quotechar"] = self.quotechar

        with open(
            self.path, mode="r", newline=self.newline, encoding=self.encoding
        ) as file:
            if by_name or self.as_dict:
                reader = csv.DictReader(file, **options)
                if not by_name:
                    fields = [reader.fieldnames[n] for n in fields]
            else:
                reader = csv.reader(file, **options)
            for chunk in itertools.islice(reader, self.skiplines, None):
                if fields and self.as_dict:
                    chunk = {n: chunk[n] for n in fields}
                elif fields:
                    chunk = [chunk[n] for n in fields]
                yield chunk

        # with open(self.path, 'r') as f:
        #     reader = csv.reader(f, delimiter=self.delimiter)
        #     while True:
        #         # Pull 10 rows at a time
        #         chunk = list(itertools.islice(reader, self.chunksize))
        #         if not chunk:
        #             break

        #         yield chunk
