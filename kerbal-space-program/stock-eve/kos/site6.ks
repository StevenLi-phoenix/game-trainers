// site6.ks -- like site5, but over a range of landing angles past periapsis (dang, set by the entry periapsis):
// for each dang in d0..d1 step ds and each orbit k <= norb, terrain min of a 1 deg neighbourhood; logs every
// candidate above hlim to 0:/llm/site6.txt (k, dang, lat, lng, h, sun elevation).
PARAMETER norb IS 40, d0 IS -4, d1 IS 40, ds IS 2, tdesc IS 560, hlim IS 3500.
LOCAL T IS ORBIT:PERIOD.
LOCAL tpe0 IS TIME:SECONDS + ETA:PERIAPSIS.
LOCAL rpe IS (POSITIONAT(SHIP, tpe0) - BODY:POSITION):NORMALIZED.
LOCAL hn IS VCRS(rpe, VELOCITYAT(SHIP, tpe0):ORBIT):NORMALIZED.
LOCAL n IS 0.
FROM { LOCAL dang IS d0. } UNTIL dang > d1 STEP { SET dang TO dang + ds. } DO {
  LOCAL rl IS (rpe * COS(dang) + VCRS(hn, rpe) * SIN(dang)):NORMALIZED.
  LOCAL gp IS BODY:GEOPOSITIONOF(BODY:POSITION + rl * BODY:RADIUS).
  LOCAL sunel IS 90 - VANG(rl, SUN:POSITION - BODY:POSITION).
  FROM { LOCAL k IS 1. } UNTIL k > norb STEP { SET k TO k + 1. } DO {
    LOCAL tl IS tpe0 + k * T + tdesc.
    LOCAL lng IS gp:LNG - (tl - TIME:SECONDS) * 360 / BODY:ROTATIONPERIOD.
    LOCAL hmin IS 1e9.
    FOR d IN LIST(LIST(0, 0), LIST(0.7, 0), LIST(-0.7, 0), LIST(0, 0.7), LIST(0, -0.7)) {
      SET hmin TO MIN(hmin, LATLNG(gp:LAT + d[0], lng + d[1]):TERRAINHEIGHT).
    }
    IF hmin > hlim {
      SET n TO n + 1.
      LOG "k " + k + " dang " + dang + " lat " + ROUND(gp:LAT, 1) + " lng " + ROUND(MOD(lng + 540, 360) - 180, 1) + " h " + ROUND(hmin) + " sun " + ROUND(sunel) TO "0:/llm/site6.txt".
    }
  }
}
PRINT "site6 done: " + n + " candidates".
