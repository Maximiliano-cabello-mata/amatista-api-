# API de Amatista en un contenedor (Azure Container Apps), con usuario sin privilegios (UID 10001).
#
# El contexto de construcción es la carpeta que contiene los dos repositorios, uno al lado del otro,
# igual que en la CI y en la VM anterior (backend/vecinos.py busca el motor como carpeta hermana):
#
#   contexto/
#     amatista-api-/      este repositorio
#     amatista-motor-/    el motor, en la revisión de amatista-api-/MOTOR_VERSION
#
#   docker build -f amatista-api-/backend/Dockerfile contexto/
#
# Lo construye .github/workflows/imagen.yml. La base y los secretos van en variables de entorno
# (DATABASE_URL, DB_ESQUEMA, AMATISTA_*): nunca dentro de la imagen.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN groupadd -g 10001 amatista && \
    useradd -u 10001 -g amatista -m -s /usr/sbin/nologin amatista

WORKDIR /app/amatista-api-/backend

# Las mismas versiones exactas que pasan la CI.
COPY amatista-api-/backend/requirements.lock ./
RUN pip install -r requirements.lock

COPY amatista-api-/MOTOR_VERSION amatista-api-/GEODA_VERSION /app/amatista-api-/
COPY amatista-api-/backend/ ./
# Solo lo que la API usa del motor: evaluar intentos, armar el complemento y leer las prácticas.
COPY amatista-motor-/engine/ /app/amatista-motor-/engine/
COPY amatista-motor-/addon/ /app/amatista-motor-/addon/
COPY amatista-motor-/practices/ /app/amatista-motor-/practices/

# Nada de secretos ni entornos locales dentro de la imagen.
RUN rm -rf .env .env.* venv tests && chown -R amatista:amatista /app

USER amatista:amatista

EXPOSE 8000
# Azure Container Apps pone su proxy delante y agrega X-Forwarded-For (ver AMATISTA_PROXY_CONFIABLE).
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", \
     "--proxy-headers", "--forwarded-allow-ips", "*", "--no-server-header"]
