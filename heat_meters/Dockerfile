FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY store.py umeter.py services.py web.py views.py style.css ui.js /app/
CMD ["python", "web.py"]
