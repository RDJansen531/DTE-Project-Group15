# The dashboard: static files served by nginx. Build context is the repository root.
FROM nginx:alpine
COPY dashboard /usr/share/nginx/html/dashboard
COPY config/home.json /usr/share/nginx/html/config/home.json
COPY docs/images/aruba_floorplan.jpg /usr/share/nginx/html/docs/images/aruba_floorplan.jpg
# Fetch three.js and MQTT.js unless they were already downloaded into dashboard/vendor/.
RUN if [ ! -f /usr/share/nginx/html/dashboard/vendor/three.module.js ]; then \
      apk add --no-cache curl && sh /usr/share/nginx/html/dashboard/get_vendor.sh; fi \
 && printf '<meta http-equiv="refresh" content="0; url=/dashboard/">' > /usr/share/nginx/html/index.html
