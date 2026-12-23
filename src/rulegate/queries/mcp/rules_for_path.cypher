// Every active rule that covers a path, nearest scope first, and the rules in
// folders inside it (an action on the whole folder reaches those too). A rule
// narrowed to some kinds of file (ONLY_FOR) is listed only when the path is, or
// holds, a file of one of those kinds ($resources), as the gate decides it.
// Order: rules about files at the path (they govern a kind that acts on the paths it is
// given, such as delete or file.write) before rules about commands run there (push, deploy);
// within each, rules whose scope covers the path, nearest first, then the ones in folders
// inside it; rules narrowed to the path's kind of file first.
MATCH (s:Scope) WHERE s.path IS NOT NULL
  AND CASE
        WHEN s.path = '' THEN NOT $target STARTS WITH '/' AND NOT $target CONTAINS '://'
        WHEN s.path = '/' THEN $target STARTS WITH '/'
        ELSE $target = s.path OR $target STARTS WITH s.path + '/'
      END
WITH s ORDER BY size(s.path) DESC LIMIT 1
WITH collect(s.id) AS found
WITH coalesce(found[0], 'global') AS here
MATCH (r:Rule {status: 'active'})-[:APPLIES_IN]->(rs:Scope)
WHERE NOT EXISTS { (r)-[:ONLY_FOR]->(:ResourceKind) }
   OR EXISTS { (r)-[:ONLY_FOR]->(x:ResourceKind) WHERE x.id IN $resources }
OPTIONAL MATCH p = SHORTEST 1 (:Scope {id: here})-[:INSIDE]->{0,20}(rs)
WITH here, r, rs, p,
     rs.path IS NOT NULL AND rs.path <> '' AND NOT rs.path STARTS WITH '/'
       AND ($target = '' OR rs.path STARTS WITH $target + '/') AS inside
WHERE p IS NOT NULL OR inside
RETURN r.id AS rule, r.effect AS effect, r.text AS text, rs.id AS scope, here AS path_scope,
       CASE WHEN p IS NULL THEN 'in a folder inside this path' ELSE 'covers this path' END AS reach,
       EXISTS { (r)-[:GOVERNS]->(:ActionKind {target: 'args'}) } AS about_files,
       [(r)-[:GOVERNS]->(k:ActionKind) | k.id] AS kinds,
       [(r)-[:ONLY_FOR]->(x:ResourceKind) | x.id] AS only_for,
       [(r)-[:REQUIRES]->(k:ActionKind) | k.id] AS requires,
       [(r)-[:EXCEPTION_TO]->(o:Rule) | o.id] AS exception_to,
       [(n:Rule {status: 'active'})-[:SUPERSEDES]->(r) | n.id] AS replaced_by
ORDER BY CASE WHEN about_files THEN 0 ELSE 1 END, CASE WHEN p IS NULL THEN 1 ELSE 0 END, coalesce(length(p), 0),
         CASE WHEN size(only_for) > 0 THEN 0 ELSE 1 END, rule
