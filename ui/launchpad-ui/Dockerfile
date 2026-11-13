FROM node:22-alpine AS build

WORKDIR /app

COPY ui/launchpad-ui/package*.json ./
RUN npm ci

COPY ui/launchpad-ui ./
ARG VITE_JUPYTER_PORT=8889
ARG VITE_MLFLOW_PORT=5001
RUN npm run build

FROM nginx:1.27-alpine

COPY ui/launchpad-ui/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80
