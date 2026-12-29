// state.ks -- log the ship's Eve-centred state (raw frame), the body spin and the body-fixed axes (north pole,
// lat 0 lng 0, lat 0 lng 90 as of now) to 0:/llm/state.txt for design/predict.py
LOCAL r IS SHIP:POSITION - BODY:POSITION.
LOCAL v IS SHIP:VELOCITY:ORBIT.
LOCAL np IS (LATLNG(90, 0):POSITION - BODY:POSITION):NORMALIZED.
LOCAL x0 IS (LATLNG(0, 0):POSITION - BODY:POSITION):NORMALIZED.
LOCAL e0 IS (LATLNG(0, 90):POSITION - BODY:POSITION):NORMALIZED.
FUNCTION vs { PARAMETER a. RETURN a:X + " " + a:Y + " " + a:Z. }
LOG "t " + TIME:SECONDS + " r " + vs(r) + " v " + vs(v) + " n " + vs(np) + " x " + vs(x0) + " e " + vs(e0)
    + " P " + BODY:ROTATIONPERIOD + " m " + SHIP:MASS TO "0:/llm/state.txt".
PRINT "state logged, alt " + ROUND(ALTITUDE / 1000, 1) + " km geo " + SHIP:GEOPOSITION:LAT + " " + SHIP:GEOPOSITION:LNG.
