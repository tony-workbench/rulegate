// Rules in the graph that the rule set being loaded does not have.
MATCH (r:Rule) WHERE NOT r.id IN $keep RETURN r.id AS id ORDER BY id
