// kl.ks -- Kerbin ascent for the heavy "Eve Return" stack (5 Mammoths, core does TEI).
// Continuous burn to orbit: pitch follows an altitude program, corrected to hold time-to-apoapsis,
// so the engines (gimbals) are always available for steering this very heavy stack.
PARAMETER tgt_ap IS 90000, turn_end IS 45000, lss IS 9, core_lim IS 100, sep_wait IS 1.5.
// sep_wait: coast after a side separation (Lander 11: outer sides still sliding past the inner ones were hit at 1.5 s)
// core_lim: thrust limit (%) of the core engine while the side boosters burn - Lander 10's core Mammoth overheated
// (1139/1000 K under Deadly Reentry) after 140 s at full throttle and exploded at separation
RUNONCEPATH("1:/elib").
SET LAST_SAFE_STAGE TO lss.   // autostage stops before firing the stage that drops the core

say("Kerbin launch to " + tgt_ap + " m, mass " + ROUND(SHIP:MASS) + " t").
SAS OFF.
RCS OFF.
LOCAL pitch IS 90.
LOCK STEERING TO HEADING(90, pitch).
LOCAL th IS 1.
LOCK THROTTLE TO th.
STAGE.
WAIT 2.
IF SHIP:PARTSTAGGED("coreengine"):LENGTH > 0 { SET SHIP:PARTSTAGGED("coreengine")[0]:THRUSTLIMIT TO core_lim. }

LOCAL last IS 0.
UNTIL PERIAPSIS > tgt_ap - 15000 OR (PERIAPSIS > 72000 AND APOAPSIS > tgt_ap + 20000) {
  // separate empty side boosters with the core throttled down: under thrust the core flew up between them and the
  // falling boosters knocked its Mammoth off (Landers 8 and 10)
  IF STAGE:READY AND STAGE:NUMBER > LAST_SAFE_STAGE {
    LOCAL need IS SHIP:MAXTHRUST < 0.01.
    LIST ENGINES IN es.
    FOR e IN es { IF e:IGNITION AND e:FLAMEOUT { SET need TO TRUE. } }
    IF need {
      SET th TO 0.
      WAIT 0.3.
      STAGE.
      say("Staged (throttle cut), now stage " + STAGE:NUMBER).
      IF SHIP:PARTSTAGGED("coreengine"):LENGTH > 0 { SET SHIP:PARTSTAGGED("coreengine")[0]:THRUSTLIMIT TO 100. }
      WAIT sep_wait.
      SET th TO 1.
    }
  }
  LOCAL vs IS SHIP:VELOCITY:SURFACE:MAG.
  LOCAL eta_ap IS ETA:APOAPSIS.
  IF eta_ap > ORBIT:PERIOD / 2 { SET eta_ap TO 0. }   // past apoapsis: treat as "need to climb"
  IF vs < 60 { SET pitch TO 90. }
  ELSE {
    LOCAL prog IS 90 * (1 - MIN(1, ALTITUDE / turn_end) ^ 0.45).
    // time-to-apoapsis hold: 45 s low in the air, 25 s near orbit
    LOCAL want IS 45 - 20 * MIN(1, ALTITUDE / 70000).
    LOCAL p IS prog.
    IF ALTITUDE > 30000 { SET p TO prog + (want - eta_ap) * 0.8. }
    IF APOAPSIS > tgt_ap { SET p TO MIN(p, prog). }
    LOCAL srfp IS 90 - VANG(UP:VECTOR, SHIP:SRFPROGRADE:VECTOR).
    LOCAL lim IS 4.
    IF ALTITUDE > 35000 { SET lim TO 20. }
    SET pitch TO MAX(-5, MIN(90, MIN(srfp + lim, MAX(srfp - lim, p)))).
  }
  // do not overshoot apoapsis by much
  IF APOAPSIS > tgt_ap + 5000 AND eta_ap > 30 { SET th TO 0.3. } ELSE { SET th TO 1. }
  IF TIME:SECONDS - last > 3 {
    SET last TO TIME:SECONDS.
    say("alt " + ROUND(ALTITUDE / 1000, 1) + "km v " + ROUND(vs) + " p " + ROUND(pitch, 1) + " Ap " + ROUND(APOAPSIS / 1000, 1) + " Pe " + ROUND(PERIAPSIS / 1000) + " eta " + ROUND(eta_ap) + " stg " + STAGE:NUMBER
        + " thr " + ROUND(SHIP:MAXTHRUST) + " m " + ROUND(SHIP:MASS) + " core " + SHIP:PARTSTAGGED("coreengine"):LENGTH
        + " err " + ROUND(VANG(SHIP:FACING:VECTOR, HEADING(90, pitch):VECTOR), 1) + " aoa " + ROUND(VANG(SHIP:FACING:VECTOR, SHIP:SRFPROGRADE:VECTOR), 1) + " q " + ROUND(SHIP:Q * 101.325, 1)).
  }
  WAIT 0.
}
SET th TO 0.
say("Orbit insertion cut-off: " + orbit_str()).
LOCK STEERING TO PROGRADE.
WAIT 2.
// trim to a near-circular orbit at the next apsis
IF APOAPSIS - PERIAPSIS > 8000 {
  add_circ_node(ETA:PERIAPSIS < ETA:APOAPSIS).
  exec_node(FALSE).
}
UNLOCK STEERING.
say("In orbit: " + orbit_str()).
