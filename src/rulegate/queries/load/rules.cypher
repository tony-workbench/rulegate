UNWIND $rows AS row
  MERGE (r:Rule {id: row.id})
  SET r.text = row.text, r.effect = row.effect, r.when = row.when,
      r.line = row.line, r.created = date(row.created),
      r.status = coalesce(row.status, 'active')
;
UNWIND $rows AS row
  MATCH (r:Rule {id: row.id}), (s:Scope {id: row.scope})
  MERGE (r)-[:APPLIES_IN]->(s)
;
UNWIND $rows AS row
  WITH row WHERE row.source IS NOT NULL
  MATCH (r:Rule {id: row.id}), (s:Source {id: row.source})
  MERGE (r)-[:STATED_IN]->(s)
;
UNWIND $rows AS row
  UNWIND coalesce(row.governs, []) AS kind
  MATCH (r:Rule {id: row.id}), (k:ActionKind {id: kind})
  MERGE (r)-[:GOVERNS]->(k)
;
UNWIND $rows AS row
  UNWIND coalesce(row.requires, []) AS kind
  MATCH (r:Rule {id: row.id}), (k:ActionKind {id: kind})
  MERGE (r)-[:REQUIRES]->(k)
;
UNWIND $rows AS row
  UNWIND coalesce(row.only_for, []) AS res
  MATCH (r:Rule {id: row.id}), (k:ResourceKind {id: res})
  MERGE (r)-[:ONLY_FOR]->(k)
;
UNWIND $rows AS row
  UNWIND coalesce(row.because_of, []) AS inc
  MATCH (r:Rule {id: row.id}), (i:Incident {id: inc})
  MERGE (r)-[:BECAUSE_OF]->(i)
;
UNWIND $rows AS row
  UNWIND coalesce(row.exception_to, []) AS other
  MATCH (r:Rule {id: row.id}), (o:Rule {id: other})
  MERGE (r)-[:EXCEPTION_TO]->(o)
;
UNWIND $rows AS row
  UNWIND coalesce(row.supersedes, []) AS other
  MATCH (r:Rule {id: row.id}), (o:Rule {id: other})
  MERGE (r)-[:SUPERSEDES]->(o)
;
UNWIND $rows AS row
  UNWIND coalesce(row.destinations, []) AS place
  MERGE (d:Destination {glob: place.glob})
  SET d.pattern = place.pattern
  WITH row, d
  MATCH (r:Rule {id: row.id})
  MERGE (r)-[:ONLY_TO]->(d)
