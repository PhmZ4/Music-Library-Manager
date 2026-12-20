import os

PORT = int(os.environ.get("MLM_PORT", "8080"))

# Tâche nocturne d'indexation (scan rapide → hash → DR, voir src/mlm/taches.py) :
# heure d'exécution (heure locale du conteneur) et interrupteur d'arrêt.
try:
    INDEXATION_HOUR = int(os.environ.get("MLM_INDEXATION_HOUR", "3"))
except ValueError:
    INDEXATION_HOUR = 3
INDEXATION_OFF = os.environ.get(
    "MLM_INDEXATION_OFF", "").strip().lower() in ("1", "true", "oui")