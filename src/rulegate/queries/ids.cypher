// The ids of every node with one label, to check a rule set's references against what the graph already holds.
MATCH (n) WHERE $label IN labels(n) RETURN n.id AS id
