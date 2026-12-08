// The action kinds that fit some words: vector search and full-text search on
// the kinds' descriptions, each ranked, fused by reciprocal rank (1 / (60 + rank)).
// A vector score of 0.5 means no likeness at all, so weaker hits are left out ($floor).
// The first branch runs only when the local model gave the words a vector ($meaning),
// and its hits count $meaning_weight times as much as one from the other searches.
CALL () {
  WITH $meaning AS m WHERE m IS NOT NULL
  MATCH (k:ActionKind) SEARCH k IN (VECTOR INDEX kind_meaning FOR m LIMIT $pool) SCORE AS s
  WHERE s >= $meaning_floor
  WITH k, s ORDER BY s DESC WITH collect(k) AS hits
  UNWIND range(0, size(hits) - 1) AS i
  RETURN hits[i] AS k, $meaning_weight / (61 + i) AS part, 'meaning' AS how
  UNION ALL
  MATCH (k:ActionKind) SEARCH k IN (VECTOR INDEX kind_vector FOR $vector LIMIT $pool) SCORE AS s
  WHERE s >= $floor
  WITH k, s ORDER BY s DESC WITH collect(k) AS hits
  UNWIND range(0, size(hits) - 1) AS i
  RETURN hits[i] AS k, 1.0 / (61 + i) AS part, 'vector' AS how
  UNION ALL
  MATCH (k:ActionKind) SEARCH k IN (FULLTEXT INDEX kind_text FOR $words LIMIT $pool) SCORE AS s
  WITH k, s ORDER BY s DESC WITH collect(k) AS hits
  UNWIND range(0, size(hits) - 1) AS i
  RETURN hits[i] AS k, 1.0 / (61 + i) AS part, 'words' AS how
}
WITH k, sum(part) AS score, collect(how) AS found_by
RETURN k.id AS id, score, found_by
ORDER BY score DESC, id
LIMIT $limit
