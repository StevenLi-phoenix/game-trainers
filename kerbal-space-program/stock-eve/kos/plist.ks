// plist.ks -- part name counts with total wet/dry mass per name
LOCAL c IS LEXICON().
FOR p IN SHIP:PARTS {
  IF NOT c:HASKEY(p:NAME) { SET c[p:NAME] TO LIST(0, 0, 0). }
  LOCAL e IS c[p:NAME].
  SET c[p:NAME] TO LIST(e[0] + 1, e[1] + p:MASS, e[2] + p:DRYMASS).
}
FOR k IN c:KEYS { LOG k + " " + c[k][0] + " " + ROUND(c[k][1], 2) + " " + ROUND(c[k][2], 2) TO "0:/llm/plist.txt". }
PRINT "plist done".
