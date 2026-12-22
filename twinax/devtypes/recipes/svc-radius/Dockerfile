# twinax recipe (Apache-2.0): a lab radius service, built by the user's own server from public packages. twinax ships this
# recipe, never the image: see twinax/NOTICE for the base image's and the package's licences.
FROM alpine:3.20@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc
RUN apk add --no-cache freeradius freeradius-utils \
 && printf '# no client until you add one (twinax writes no secret)\n' > /etc/raddb/clients.conf
COPY start.sh /usr/local/bin/twinax-start
CMD ["/bin/sh", "/usr/local/bin/twinax-start"]
