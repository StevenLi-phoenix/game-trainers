// esetup.ks -- copy Eve mission scripts from the archive to the local volume.
PARAMETER files IS LIST("elib", "kl").
FOR f IN files {
  COPYPATH("0:/llm/" + f + ".ks", "1:/" + f + ".ks").
}
SWITCH TO 1.
LIST FILES.
PRINT "esetup done, free " + CORE:VOLUME:FREESPACE.
