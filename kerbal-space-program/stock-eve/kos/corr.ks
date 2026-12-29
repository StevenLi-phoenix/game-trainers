// corr.ks -- execute the next node on the named engine(s) with SAS hold, no staging; engines off after.
PARAMETER ename IS "Size3EngineCluster".
RUNONCEPATH("1:/elib").
LOCAL es IS LIST().
LIST ENGINES IN es.
FOR e IN es { IF e:NAME = ename OR e:TAG = ename { e:ACTIVATE(). } }
SET LAST_SAFE_STAGE TO STAGE:NUMBER.
SET USE_SAS TO TRUE.
IF HASNODE { exec_node(TRUE). } ELSE { say("corr: no node"). }
LIST ENGINES IN es.
FOR e IN es { IF e:IGNITION { e:SHUTDOWN(). } }
SAS OFF.
