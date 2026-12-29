// eland4.ks -- Eve Lander 4: entry behind a 15 m HIAD with a 15 m HIAD rear drag umbrella, then landing.
//   RUNPATH("1:/eland4", "prep")   inflate both HIADs (drops the capture stage only if still attached)
//   RUNPATH("1:/eland4", "land")   hold retrograde through entry, chutes, drop the rear HIAD, near the
//                                  ground drop the front HIAD and side-step it on the Vectors, touch down
// Stages left after the capture stage: 4 chutes, 3 front HIAD sep, 2 Vectors, 1 booster sep, 0 core sep.
PARAMETER mode IS "land", step_h IS 550, step_d IS 24.
RUNONCEPATH("1:/elib").

FUNCTION radar { RETURN SHIP:BOUNDS:BOTTOMALTRADAR. }
FUNCTION chute_action {
  PARAMETER idx.
  FOR p IN SHIP:PARTSNAMED("parachuteRadial") {
    LOCAL m IS p:GETMODULE("ModuleParachute").
    m:DOACTION(m:ALLACTIONNAMES[idx], TRUE).
  }
}
FUNCTION inflate {
  PARAMETER tg.
  FOR p IN SHIP:PARTSTAGGED(tg) {
    LOCAL m IS p:GETMODULE("ModuleAnimateGeneric").
    IF m:ALLACTIONNAMES:LENGTH > 0 { m:DOACTION(m:ALLACTIONNAMES[0], TRUE). }
  }
}

IF mode = "prep" {
  LIST ENGINES IN es.
  FOR e IN es { IF e:IGNITION { e:SHUTDOWN(). } }
  // never stage the HIAD off: the capture stage may already be gone (autostage when it ran dry)
  IF SHIP:PARTSTAGGED("capdec"):LENGTH > 0 { STAGE. WAIT 3. }
  inflate("hiad").
  inflate("rhiad").
  WAIT 5.
  say("prep4: stage " + STAGE:NUMBER + " hiad " + SHIP:PARTSTAGGED("hiad"):LENGTH + " rhiad " + SHIP:PARTSTAGGED("rhiad"):LENGTH
      + " pe in " + ROUND(ETA:PERIAPSIS) + " s, EC " + ROUND(SHIP:ELECTRICCHARGE)).
}
ELSE IF mode = "land" OR mode = "step" {
  // "step" resumes from the eve7_prestep save (under chutes, rear HIADs gone) for the touchdown only
  GLOBAL tl IS 0.
  IF mode = "land" {
  SAS ON.
  WAIT 0.3.
  SET SASMODE TO "RETROGRADE".
  LOCAL vprev IS SHIP:VELOCITY:SURFACE.
  LOCAL tp IS TIME:SECONDS.
  LOCAL gmax IS 0.
  LOCAL amax IS 0.
  UNTIL ALTITUDE < 30000 AND SHIP:VELOCITY:SURFACE:MAG < 250 {
    WAIT 0.2.
    IF ALTITUDE < 95000 { SET amax TO MAX(amax, VANG(SHIP:FACING:VECTOR, -SHIP:VELOCITY:SURFACE)). }
    // skipped back out of the atmosphere: coast to the next pass
    IF ALTITUDE > 95000 AND VERTICALSPEED > 0 AND ETA:PERIAPSIS > 400 {
      say("pass done: " + orbit_str() + " max aoa " + ROUND(amax, 1) + " gmax " + ROUND(gmax, 1)).
      SET amax TO 0.
      WAIT UNTIL ALTITUDE < 100000 AND VERTICALSPEED < 0.
      SAS ON.
      WAIT 0.3.
      SET SASMODE TO "RETROGRADE".
    }
    LOCAL dt IS TIME:SECONDS - tp.
    IF dt > 0 {
      SET gmax TO MAX(gmax, ((SHIP:VELOCITY:SURFACE - vprev) / dt):MAG / CONSTANT:G0).
    }
    SET vprev TO SHIP:VELOCITY:SURFACE.
    SET tp TO TIME:SECONDS.
    LOCAL lp IS 4.
    IF ALTITUDE < 66000 { SET lp TO 1. }
    IF TIME:SECONDS - tl > lp AND ALTITUDE < 95000 {
      SET tl TO TIME:SECONDS.
      say("entry alt " + ROUND(ALTITUDE / 1000, 1) + "km v " + ROUND(SHIP:VELOCITY:SURFACE:MAG) + " gmax " + ROUND(gmax, 1)
          + " aoa " + ROUND(VANG(SHIP:FACING:VECTOR, -SHIP:VELOCITY:SURFACE), 1) + " maxaoa " + ROUND(amax, 1)
          + " parts " + SHIP:PARTS:LENGTH).
    }
  }
  say("entry done alt " + ROUND(ALTITUDE / 1000, 1) + "km v " + ROUND(SHIP:VELOCITY:SURFACE:MAG) + " gmax " + ROUND(gmax, 1)
      + " parts " + SHIP:PARTS:LENGTH).

  // no chutes yet: armed at ~220 m/s (entry done) their semi-deployed drag jerked the boosters and broke the
  // rear train; ride the HIADs (~75-90 m/s) down to 1150 m, drop the train, then arm the chutes (full at 1000 m)
  UNTIL radar() < 1600 {
    IF TIME:SECONDS - tl > 5 {
      SET tl TO TIME:SECONDS.
      say("descent alt " + ROUND(ALTITUDE) + " radar " + ROUND(radar()) + " v " + ROUND(SHIP:VELOCITY:SURFACE:MAG, 1)).
    }
    WAIT 0.5.
  }
  // chutes now, at ~75 m/s with the HIADs still on (opening at ~110-140 m/s after the train drop broke Lander 9
  // apart at the booster decouplers); full deploy at 1500 m, then drop the train once they have slowed us
  FOR p IN SHIP:PARTSNAMED("parachuteRadial") {
    LOCAL m IS p:GETMODULE("ModuleParachute").
    FOR f IN m:ALLFIELDNAMES { IF f = "高度" OR f:CONTAINS("ltitude") { m:SETFIELD(f, 1500). } }
  }
  WAIT UNTIL STAGE:READY.
  STAGE.
  CHUTESSAFE ON.
  WHEN NOT CHUTESSAFE THEN { CHUTESSAFE ON. RETURN TRUE. }
  UNTIL VERTICALSPEED > -35 OR radar() < 700 {
    IF TIME:SECONDS - tl > 1 { SET tl TO TIME:SECONDS. say("chutes+train radar " + ROUND(radar()) + " vs " + ROUND(VERTICALSPEED, 1) + " parts " + SHIP:PARTS:LENGTH). }
    WAIT 0.2.
  }
  // rear HIAD train off in ONE piece at the docking port: firing every HIAD's omni decoupler set the 0.3 t
  // service bays loose, they fell as fast as the lander and rained onto it once the chutes slowed it (Lander 9)
  LOCAL dn IS SHIP:PARTSTAGGED("lport")[0]:GETMODULE("ModuleDockingNode").
  LOCAL ev IS "".
  FOR n IN dn:ALLEVENTNAMES { IF n:CONTAINS("分离") OR n:CONTAINS("ecouple") OR n:CONTAINS("节点") { SET ev TO n. } }
  say("rear train events: " + dn:ALLEVENTNAMES:JOIN(",") + " -> " + ev).
  IF ev <> "" { dn:DOEVENT(ev). }
  ELSE {
    LOCAL h1 IS SHIP:PARTSTAGGED("rhiad")[0].
    FOR p IN SHIP:PARTSTAGGED("rhiad") { IF VDOT(p:POSITION - SHIP:ROOTPART:POSITION, SHIP:FACING:VECTOR) < VDOT(h1:POSITION - SHIP:ROOTPART:POSITION, SHIP:FACING:VECTOR) { SET h1 TO p. } }
    LOCAL m IS h1:GETMODULE("ModuleDecouple").
    m:DOEVENT(m:ALLEVENTNAMES[0]).
  }
  WAIT 1.
  SET SASMODE TO "STABILITYASSIST".
  say("rear HIAD off: alt " + ROUND(ALTITUDE) + " radar " + ROUND(radar()) + " v " + ROUND(SHIP:VELOCITY:SURFACE:MAG, 1) + " parts " + SHIP:PARTS:LENGTH).
  }
  UNTIL radar() < step_h {
    IF TIME:SECONDS - tl > 5 {
      SET tl TO TIME:SECONDS.
      say("chutes radar " + ROUND(radar()) + " vs " + ROUND(VERTICALSPEED, 1) + " gs " + ROUND(GROUNDSPEED, 1)).
    }
    WAIT 0.2.
  }

  // drop the front HIAD and side-step it: it falls slower than the lander, so it must not stay below us
  LOCAL rel IS SHIP:GEOPOSITION.
  // Fuel-lean touchdown (Lander 7's 60 s chute-assisted hover would have cost ~600 m/s of ascent margin):
  // A) Vectors lit at zero throttle, then HIAD release + full throttle in the same tick for 0.8 s: the exhaust
  //    blasts the released HIAD away and we stop sinking onto it;
  // B) 1.2 s full-throttle burn tilted 30 deg: side-step (chute drag kills the sideways speed after ~25 m);
  // C) fall on the chutes, engines idle; D) suicide burn to touchdown at -1.5 m/s with small tilt for vh.
  LIST ENGINES IN es.
  LOCAL th IS 0.
  LOCK THROTTLE TO th.
  FOR e IN es { IF e:NAME = "SSME" AND NOT e:IGNITION { e:ACTIVATE(). } }
  // pick the side-step target: the flattest spot 25-55 m away (pad tests: the lander tips on steep ground)
  FUNCTION slope_at {
    PARAMETER pos.
    LOCAL g0 IS BODY:GEOPOSITIONOF(pos).
    LOCAL k IS 6 / (BODY:RADIUS * CONSTANT:PI / 180).
    LOCAL gx IS (LATLNG(g0:LAT, g0:LNG + k / COS(g0:LAT)):TERRAINHEIGHT - LATLNG(g0:LAT, g0:LNG - k / COS(g0:LAT)):TERRAINHEIGHT) / 12.
    LOCAL gy IS (LATLNG(g0:LAT + k, g0:LNG):TERRAINHEIGHT - LATLNG(g0:LAT - k, g0:LNG):TERRAINHEIGHT) / 12.
    RETURN ARCTAN(SQRT(gx * gx + gy * gy)).
  }
  LOCAL dir IS NORTH:VECTOR.
  LOCAL step_m IS 25.
  LOCAL best IS 1e9.
  LOCAL here IS slope_at(SHIP:POSITION).
  FOR az IN LIST(0, 45, 90, 135, 180, 225, 270, 315) {
    LOCAL dv IS (ANGLEAXIS(az, UP:VECTOR) * NORTH:VECTOR):NORMALIZED.
    FOR dist IN LIST(25, 40, 55) {
      LOCAL sl IS slope_at(SHIP:POSITION + dv * dist).
      // prefer near spots: 1 deg of slope is worth 10 m
      LOCAL sc IS sl + (dist - 25) / 10.
      IF sc < best { SET best TO sc. SET dir TO dv. SET step_m TO dist. }
    }
  }
  say("site pick: here " + ROUND(here, 1) + " deg, going " + step_m + " m to a " + ROUND(best - (step_m - 25) / 10, 1) + " deg spot").
  LOCAL sv IS UP:VECTOR.
  LOCK STEERING TO LOOKDIRUP(sv, SHIP:FACING:TOPVECTOR).
  SAS OFF.
  WAIT 0.5.
  LOCAL hd IS SHIP:PARTSTAGGED("hiaddec")[0]:GETMODULE("ModuleDecouple").
  // Burn the HIAD off instead of releasing it: a released 15 m disk under the engines swung into a booster on most
  // tries. The exhaust heats the part it hits (~165 kW per kN, engines get no splashback in stock), the push on the
  // still-attached HIAD cancels the thrust, and once it overheats it is simply gone. Fallback: decouple after 12 s.
  SET th TO 0.3.
  LOCAL tb0 IS TIME:SECONDS.
  UNTIL SHIP:PARTSTAGGED("hiad"):LENGTH = 0 OR TIME:SECONDS - tb0 > 3 { WAIT 0.1. }
  say("hiad burn-off: " + ROUND(TIME:SECONDS - tb0, 1) + " s, hiad left " + SHIP:PARTSTAGGED("hiad"):LENGTH + " parts " + SHIP:PARTS:LENGTH).
  IF SHIP:PARTSTAGGED("hiad"):LENGTH > 0 { hd:DOEVENT(hd:ALLEVENTNAMES[0]). WAIT 0. }
  SET th TO 1.
  WAIT 0.5.
  LIST ENGINES IN es.
  say("release: h " + ROUND(radar(), 1) + " vs " + ROUND(VERTICALSPEED, 1) + " parts " + SHIP:PARTS:LENGTH + " avth " + ROUND(SHIP:AVAILABLETHRUST)).
  SET sv TO (UP:VECTOR * COS(30) + dir * SIN(30)):NORMALIZED.
  WAIT UNTIL VANG(SHIP:FACING:VECTOR, sv) < 8 OR radar() < 120.
  WAIT 1.2 * step_m / 25.
  SET th TO 0.
  SET sv TO UP:VECTOR.
  // legs only now: extended over the 15 m HIAD they snag it as the exhaust blasts it away (lost a booster once)
  FOR p IN SHIP:PARTSNAMED("landingLeg1-2") {
    LOCAL m IS p:GETMODULE("ModuleWheelDeployment").
    IF m:ALLEVENTNAMES:LENGTH > 0 AND (m:ALLEVENTNAMES[0] = "展开" OR m:ALLEVENTNAMES[0] = "Extend") { m:DOEVENT(m:ALLEVENTNAMES[0]). }
  }
  say("stepped: h " + ROUND(radar(), 1) + " vs " + ROUND(VERTICALSPEED, 1) + " vh " + ROUND(GROUNDSPEED, 1) + " off " + ROUND(VDOT(VXCL(UP:VECTOR, SHIP:POSITION - rel:POSITION), dir), 1)).
  LOCAL burning IS FALSE.
  UNTIL SHIP:STATUS = "LANDED" OR SHIP:STATUS = "SPLASHED" {
    LOCAL h IS radar().
    LOCAL g IS BODY:MU / (BODY:RADIUS + ALTITUDE) ^ 2.
    LOCAL amaxe IS MAX(0.1, SHIP:AVAILABLETHRUST / SHIP:MASS).
    LOCAL vh IS VXCL(UP:VECTOR, SHIP:VELOCITY:SURFACE).
    LOCAL vs IS VERTICALSPEED.
    IF NOT burning {
      SET sv TO UP:VECTOR.
      // start when the stopping distance at ~85% thrust (plus 6 m) reaches the ground
      IF vs < 0 AND h < vs * vs / (2 * MAX(1, 0.85 * amaxe - g)) + 6 { SET burning TO TRUE. }
      IF h < 8 { SET burning TO TRUE. }
    }
    IF burning {
      LOCAL vt IS -MAX(1.5, MIN(8, h / 3)).
      // pad tests: the lander tips over if it touches down with more than ~1 m/s sideways; null it first
      // (hover at 3 m until below 0.4 m/s)
      IF h < 4 AND vh:MAG > 0.4 { SET vt TO 0.3. }
      LOCAL av IS g + 2.0 * (vt - vs).
      LOCAL ah IS -vh * 1.5.
      IF ah:MAG > g * TAN(12) { SET ah TO ah:NORMALIZED * g * TAN(12). }
      LOCAL acc IS UP:VECTOR * MAX(0.5, av) + ah.
      SET sv TO acc:NORMALIZED.
      SET th TO MIN(1, MAX(0, VDOT(acc, SHIP:FACING:VECTOR) / amaxe)).
    }
    IF TIME:SECONDS - tl > 0.5 {
      SET tl TO TIME:SECONDS.
      say("td h " + ROUND(h, 1) + " vs " + ROUND(vs, 1) + " vh " + ROUND(vh:MAG, 1) + " th " + ROUND(th, 2) + " burn " + burning
          + " tilt " + ROUND(VANG(SHIP:FACING:VECTOR, UP:VECTOR), 1) + " parts " + SHIP:PARTS:LENGTH).
    }
    WAIT 0.
  }
  // cut everything at once: held thrust on the ground tipped Lander 8 over (asymmetric thrust / gimbal torque)
  SET th TO 0.
  SET SHIP:CONTROL:PILOTMAINTHROTTLE TO 0.
  UNLOCK STEERING.
  SAS OFF.
  // touchdown forensics: 0.1 s log of tilt, vertical speed and which parts disappear
  LOCAL names IS LIST().
  FOR q IN SHIP:PARTS { names:ADD(q:NAME + "/" + q:UID). }
  LOCAL t0 IS TIME:SECONDS.
  UNTIL TIME:SECONDS - t0 > 4 {
    LOCAL now IS LIST().
    FOR q IN SHIP:PARTS { now:ADD(q:NAME + "/" + q:UID). }
    IF now:LENGTH <> names:LENGTH {
      LOCAL gone IS "".
      FOR nm IN names { IF NOT now:CONTAINS(nm) { SET gone TO gone + nm:SPLIT("/")[0] + " ". } }
      say("tdlog t+" + ROUND(TIME:SECONDS - t0, 2) + " lost: " + gone).
      SET names TO now.
    }
    say("tdlog t+" + ROUND(TIME:SECONDS - t0, 2) + " tilt " + ROUND(VANG(SHIP:FACING:VECTOR, UP:VECTOR), 2) + " vs " + ROUND(VERTICALSPEED, 2) + " th " + ROUND(th, 2) + " st " + SHIP:STATUS).
    WAIT 0.1.
  }
  // ease the throttle off over 2 s (no SAS on the ground: it can rock a lander standing on its nozzles)
  FROM { LOCAL k IS 10. } UNTIL k < 0 STEP { SET k TO k - 1. } DO { SET th TO th * k / 10. WAIT 0.2. }
  SET th TO 0.
  UNLOCK THROTTLE.
  SET SHIP:CONTROL:PILOTMAINTHROTTLE TO 0.
  UNLOCK STEERING.
  SAS OFF.
  LIST ENGINES IN es.
  FOR e IN es { IF e:IGNITION { e:SHUTDOWN(). } }
  chute_action(1).
  WAIT 5.
  say("LANDED at " + ROUND(SHIP:GEOPOSITION:LAT, 3) + "," + ROUND(SHIP:GEOPOSITION:LNG, 3) + " alt " + ROUND(ALTITUDE)
      + " parts " + SHIP:PARTS:LENGTH + " step " + ROUND(VDOT(VXCL(UP:VECTOR, SHIP:POSITION - rel:POSITION), dir), 1) + " m tilt "
      + ROUND(VANG(SHIP:FACING:VECTOR, UP:VECTOR), 1) + " LF " + ROUND(SHIP:LIQUIDFUEL) + " OX " + ROUND(SHIP:OXIDIZER)).
}
