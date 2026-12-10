FROM node:24.18.0-bookworm-slim@sha256:6f7b03f7c2c8e2e784dcf9295400527b9b1270fd37b7e9a7285cf83b6951452d AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm install --global npm@11.6.4 && npm ci
COPY . .
RUN npm run build

FROM nginx:1.30.9-alpine@sha256:f0727776f9401cbf050049551a438f4a5343b007220b14c9432af54a0bb9a849
RUN apk add --no-cache --upgrade \
        busybox=1.37.0-r32 busybox-binsh=1.37.0-r32 ssl_client=1.37.0-r32 zlib=1.4-r0
COPY nginx.conf /etc/nginx/nginx.conf
COPY --from=build /app/dist/ /usr/share/nginx/html/
COPY container-notices/ /usr/share/doc/tachyron/
RUN apk --no-network info --verbose > /usr/share/doc/tachyron/alpine-packages.txt
USER nginx
ENTRYPOINT ["nginx"]
CMD ["-g", "daemon off;"]
