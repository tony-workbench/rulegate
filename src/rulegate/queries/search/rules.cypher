// The rules that fit some words and reach a folder. A rule is found by its own
// text, or through a kind it governs (or a narrower kind of it) that the words
// find; both by vector and full-text search, fused by reciprocal rank. The walk
// up the folder tree at the end is the same one every decision uses, so a rule
// that does not apply in this folder is dropped by the graph, not by a score.
// The two meaning branches run only when the local model gave the words a vector,
// and their hits count $meaning_weight times as much as one from the other searches.
CALL () {
  WITH $meaning AS m WHERE m IS NOT NULL
  MATCH (r:Rule) SEARCH r IN (VECTOR INDEX rule_meaning FOR m LIMIT $pool) SCORE AS s
  WHERE s >= $meaning_floor
  WITH r, s ORDER BY s DESC WITH collect(r) AS hits
  UNWIND range(0, size(hits) - 1) AS i
  RETURN hits[i] AS r, $meaning_weight / (61 + i) AS part, 'rule text' AS how
  UNION ALL
  WITH $meaning AS m WHERE m IS NOT NULL
  MATCH (k:ActionKind) SEARCH k IN (VECTOR INDEX kind_meaning FOR m LIMIT $pool) SCORE AS s
  WHERE s >= $meaning_floor
  WITH k, s ORDER BY s DESC WITH collect(k) AS hits
  UNWIND range(0, size(hits) - 1) AS i
  WITH hits[i] AS found, i
  MATCH (found)-[:KIND_OF*0..20]->(:ActionKind)<-[:GOVERNS]-(r:Rule)
  RETURN DISTINCT r, $meaning_weight / (61 + i) AS part, 'kind ' + found.id AS how
  UNION ALL
  MATCH (r:Rule) SEARCH r IN (VECTOR INDEX rule_vector FOR $vector LIMIT $pool) SCORE AS s
  WHERE s >= $floor
  WITH r, s ORDER BY s DESC WITH collect(r) AS hits
  UNWIND range(0, size(hits) - 1) AS i
  RETURN hits[i] AS r, 1.0 / (61 + i) AS part, 'rule text' AS how
  UNION ALL
  MATCH (r:Rule) SEARCH r IN (FULLTEXT INDEX rule_text FOR $words LIMIT $pool) SCORE AS s
  WITH r, s ORDER BY s DESC WITH collect(r) AS hits
  UNWIND range(0, size(hits) - 1) AS i
  RETURN hits[i] AS r, 1.0 / (61 + i) AS part, 'rule text' AS how
  UNION ALL
  MATCH (k:ActionKind) SEARCH k IN (VECTOR INDEX kind_vector FOR $vector LIMIT $pool) SCORE AS s
  WHERE s >= $floor
  WITH k, s ORDER BY s DESC WITH collect(k) AS hits
  UNWIND range(0, size(hits) - 1) AS i
  WITH hits[i] AS found, i
  MATCH (found)-[:KIND_OF*0..20]->(:ActionKind)<-[:GOVERNS]-(r:Rule)
  RETURN DISTINCT r, 1.0 / (61 + i) AS part, 'kind ' + found.id AS how
  UNION ALL
  MATCH (k:ActionKind) SEARCH k IN (FULLTEXT INDEX kind_text FOR $words LIMIT $pool) SCORE AS s
  WITH k, s ORDER BY s DESC WITH collect(k) AS hits
  UNWIND range(0, size(hits) - 1) AS i
  WITH hits[i] AS found, i
  MATCH (found)-[:KIND_OF*0..20]->(:ActionKind)<-[:GOVERNS]-(r:Rule)
  RETURN DISTINCT r, 1.0 / (61 + i) AS part, 'kind ' + found.id AS how
}
WITH r, sum(part) AS score, collect(DISTINCT how) AS found_by
WHERE r.status = 'active'
MATCH (r)-[:APPLIES_IN]->(rs:Scope)
MATCH (:Scope {id: $scope})-[:INSIDE*0..20]->(rs)
WITH DISTINCT r, score, found_by
RETURN r.id AS id, r.text AS text, r.effect AS effect, score, found_by,
       [(r)-[:STATED_IN]->(src:Source) | src.file + ':' + toString(r.line)] AS source
ORDER BY score DESC, id
LIMIT $limit
