MATCH (r:Rule {id: $id})
OPTIONAL MATCH (r)-[:STATED_IN]->(src:Source)
RETURN r.text AS text, r.effect AS effect, toString(r.created) AS created,
       src.file + ':' + toString(r.line) AS at, src.author AS author,
       [(r)-[:APPLIES_IN]->(s:Scope) | s.id] AS scopes,
       [(r)-[:GOVERNS]->(k:ActionKind) | k.id] AS governs,
       [(r)-[:BECAUSE_OF]->(i:Incident) | toString(i.on) + ' ' + i.text] AS because_of,
       [(r)-[:BECAUSE_OF]->(:Incident)-[:ABOUT]->(a:Action) | a.text] AS after_action,
       [(r)-[:SUPERSEDES*1..20]->(o:Rule) | o.id + ': ' + o.text] AS replaces,
       [(n:Rule)-[:SUPERSEDES]->(r) | n.id + ': ' + n.text] AS replaced_by,
       [(e:Rule)-[:EXCEPTION_TO]->(r) | e.id + ': ' + e.text] AS exceptions,
       [(r)-[:EXCEPTION_TO]->(o:Rule) | o.id + ': ' + o.text] AS exception_to,
       [(r)-[:BECAUSE_OF]->(:Incident)<-[:BECAUSE_OF]-(sib:Rule) WHERE sib <> r | sib.id] AS same_cause,
       COUNT { (:Action)-[:DECIDED_BY]->(r) } AS times_used
