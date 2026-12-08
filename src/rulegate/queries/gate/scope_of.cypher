MATCH (s:Scope) WHERE s.path IS NOT NULL
  AND CASE
        WHEN s.path = '' THEN NOT $target STARTS WITH '/' AND NOT $target CONTAINS '://'
        WHEN s.path = '/' THEN $target STARTS WITH '/'
        ELSE $target = s.path OR $target STARTS WITH s.path + '/'
      END
RETURN s.id AS id ORDER BY size(s.path) DESC LIMIT 1
