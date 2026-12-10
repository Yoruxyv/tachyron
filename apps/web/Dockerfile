FROM node:24.18.0-bookworm-slim@sha256:6f7b03f7c2c8e2e784dcf9295400527b9b1270fd37b7e9a7285cf83b6951452d AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm install --global npm@11.6.4 && npm ci
COPY . .
RUN npm run build

FROM nginx:1.30.8-alpine@sha256:8eb04fe3b385090e9aa02961f77398ad09b6bf33ab07f6669a5bb7acce22c0d3
COPY nginx.conf /etc/nginx/nginx.conf
COPY --from=build /app/dist/ /usr/share/nginx/html/
COPY container-notices/ /usr/share/doc/tachyron/
RUN apk info --verbose > /usr/share/doc/tachyron/alpine-packages.txt
USER nginx
ENTRYPOINT ["nginx"]
CMD ["-g", "daemon off;"]
