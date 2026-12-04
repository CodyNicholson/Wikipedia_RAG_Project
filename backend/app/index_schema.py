"""The search index schema, shared by the index builder and the API server."""

from __future__ import annotations

import tantivy

# en_stem = lowercase + English stemming, so "elected" matches "election"/"elect".
TOKENIZER = "en_stem"


def build_schema() -> tantivy.Schema:
    sb = tantivy.SchemaBuilder()
    # Positions on the title only (short): enough for exact-title boosts, and the body index
    # stays ~30% smaller without them.
    sb.add_text_field("title", stored=True, tokenizer_name=TOKENIZER, index_option="position")
    sb.add_text_field("section", stored=True, tokenizer_name=TOKENIZER, index_option="freq")
    sb.add_text_field("body", stored=True, tokenizer_name=TOKENIZER, index_option="freq")
    sb.add_integer_field("article_id", stored=True, indexed=True, fast=True)
    sb.add_integer_field("passage", stored=True, indexed=False)
    return sb.build()
