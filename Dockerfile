FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    DATA_FILE=/data/data.json \
    JOBS_DIR=/jobs

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY ap_client.py bot.py checks.py jobs.py recap.py storage.py upload_commands.py uploads.py ./

# Utilisateur non-root ; /data est le volume qui contient data.json (mots de passe en clair : reste en 0600)
# et les fichiers envoyés ; /jobs/{in,out} sont partagés avec le conteneur de génération (même UID)
RUN useradd --system --uid 1000 bot && mkdir -p /data /jobs/in /jobs/out && chown -R bot /data /jobs
USER bot
VOLUME /data

CMD ["python", "bot.py"]
