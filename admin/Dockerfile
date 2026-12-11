# Сборка отделена от отдачи: в финальный образ попадает только статика,
# без node_modules и исходников.
FROM node:20-alpine AS builder

WORKDIR /build

COPY package.json package-lock.json* ./
RUN npm ci

COPY tsconfig.json vite.config.ts index.html ./
COPY src ./src

# Адрес API попадает в бандл на этапе сборки: это статика, читать переменные окружения
# в браузере ей неоткуда. При смене адреса образ пересобирается.
ARG VITE_API_URL=http://localhost:8000
ENV VITE_API_URL=$VITE_API_URL

RUN npm run build


FROM nginx:1.27-alpine AS runtime

COPY --from=builder /build/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY security-headers.conf /etc/nginx/security-headers.conf

EXPOSE 80

# Адрес указан явно, а не через localhost: имя резолвится в IPv6, и проверка зависела бы
# от того, слушает ли сервер оба стека.
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD wget -q --spider http://127.0.0.1/ || exit 1

CMD ["nginx", "-g", "daemon off;"]
