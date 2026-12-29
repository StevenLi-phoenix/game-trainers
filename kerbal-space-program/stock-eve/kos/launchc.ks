// launchc.ks -- launch a VAB craft by name via KUNIVERSE:CRAFTLIST (GETCRAFT can build an empty path after a menu load)
PARAMETER cname.
LOCAL found IS FALSE.
FOR c IN KUNIVERSE:CRAFTLIST() {
  IF c:NAME = cname AND NOT found { SET found TO TRUE. PRINT "launching " + c:NAME. KUNIVERSE:LAUNCHCRAFT(c). }
}
IF NOT found { PRINT "craft not found: " + cname + " (" + KUNIVERSE:CRAFTLIST():LENGTH + " crafts)". }
