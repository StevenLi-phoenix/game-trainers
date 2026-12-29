// Survey the ground track over one revolution. The future longitude is
// adjusted for lunar rotation between now and the predicted crossing.
local b is ship:body.
local sunlight is (body("Sun"):position - b:position):normalized.
local baseut is time:seconds.
from {local j is 0.} until j>=16 step {set j to j+1.} do {
  local dt is ship:orbit:period*j/16.
  local pos is positionat(ship,baseut+dt)-b:position.
  local geo is b:geopositionof(pos+b:position).
  local site is latlng(geo:lat,geo:lng-360*dt/b:rotationperiod).
  print round(dt)+" "+round(geo:lat,2)+" "+round(site:lng,2)+" "+round(site:terrainheight)+" "+round(90-vang(pos,sunlight),1).
}
