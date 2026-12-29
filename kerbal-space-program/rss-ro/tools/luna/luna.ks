// Read commands only from the mission archive. Never stage on boot.
wait 3.
log "BOOT " + time:seconds + " " + ship:name to "0:/luna.log".
list resources in inventory.
for res in inventory {
  log res:name + " " + res:amount to "0:/luna.log".
}
local seqno is 0.
until false {
  log time:seconds + " " + ship:mass + " " + stage:number + " " + ship:availablethrust + " " + ship:altitude + " " + ship:verticalspeed to "0:/luna.log".
  if exists("0:/luna_command.ks") {
    set seqno to seqno + 1.
    local filename is "1:/seq" + seqno + ".ks".
    copypath("0:/luna_command.ks",filename).
    deletepath("0:/luna_command.ks").
    log filename to "0:/luna.log".
    runpath(filename).
    deletepath(filename).
  }
  wait 2.
}
