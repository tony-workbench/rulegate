// Every rule that reaches this action. Walk up the kind tree from what the
// action is, and up the scope tree from where it happens; keep the rules where
// the two walks meet. When the action reaches a whole folder, rules that apply
// in folders inside it reach it too. A narrowed restriction holds if any touched
// file is of its kind; a narrowed permission only if every touched file is.
MATCH pk = SHORTEST 1 (a:ActionKind {id: $kind})-[:KIND_OF]->{0,20}(k:ActionKind)<-[:GOVERNS]-(r:Rule {status: 'active'})
MATCH (r)-[:APPLIES_IN]->(rs:Scope)
OPTIONAL MATCH ps = SHORTEST 1 (:Scope {id: $scope})-[:INSIDE]->{0,20}(rs)
WITH r, pk, ps,
     $subtree AND rs.path IS NOT NULL AND NOT rs.path STARTS WITH '/'
       AND ($target = '' OR rs.path = $target OR rs.path STARTS WITH $target + '/') AS inside
WHERE ps IS NOT NULL OR inside
WITH r, min(length(pk)) AS kind_dist, min(CASE WHEN ps IS NULL THEN null ELSE length(ps) END) AS scope_dist
WHERE (NOT EXISTS { (r)-[:ONLY_FOR]->(:ResourceKind) }
   OR EXISTS { (r)-[:ONLY_FOR]->(rk:ResourceKind)
               WHERE rk.id IN CASE WHEN r.effect = 'allow' THEN $all_resources ELSE $resources END })
// A rule kept to some places (only_to: the analytics bucket) reaches a copy to them: a permission only when
// every place the command sends to is one of them, a restriction when any is (or the places are not known).
  AND (NOT EXISTS { (r)-[:ONLY_TO]->(:Destination) }
   OR CASE WHEN r.effect = 'allow'
        THEN size($destinations) > 0
             AND ALL(place IN $destinations WHERE EXISTS { (r)-[:ONLY_TO]->(d:Destination) WHERE place =~ d.pattern })
        ELSE size($destinations) = 0
             OR ANY(place IN $destinations WHERE EXISTS { (r)-[:ONLY_TO]->(d:Destination) WHERE place =~ d.pattern })
      END)
RETURN r.id AS id, r.text AS text, r.effect AS effect, r.when AS when,
       coalesce(scope_dist, 0) AS scope_dist, scope_dist IS NULL AS inner, kind_dist,
       EXISTS { (r)-[:ONLY_FOR]->(:ResourceKind) } AS narrowed,
       [(x:Rule {status: 'active'})-[:SUPERSEDES]->(r) | x.id] AS superseded_by,
       [(x:Rule)-[:EXCEPTION_TO]->(r) | x.id] AS exceptions,
       [(r)-[:REQUIRES]->(q:ActionKind) | q.id] AS requires,
       [(r)-[:BECAUSE_OF]->(i:Incident) | i.text] AS why,
       [(r)-[:STATED_IN]->(src:Source) | src.file + ':' + toString(r.line)] AS source
ORDER BY id
