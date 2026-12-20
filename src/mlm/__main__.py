"""MLM — point d'entrée du conteneur."""
import uvicorn
from . import auth, config, db, logs, taches


def _recuperer_jobs_interrompus():
    """Vague 1, P1.2 : au démarrage, les jobs 'en_cours' d'un processus
    précédent (crash, redémarrage Docker) sont passés en 'echec' — sans ça
    ils bloqueraient les re-lancements (hash/mesure) pour toujours."""
    try:
        c = db.connect()
        n = c.execute(
            "UPDATE jobs SET statut='echec', fini_le=coalesce(fini_le, cree_le), "
            "detail=coalesce(detail,'')||' — interrompu (redémarrage du service)'"
            " WHERE statut='en_cours'").rowcount
        if n:
            c.commit()
            logs.get("job").warning("%d job(s) interrompu(s) passé(s) en 'echec' au démarrage", n)
        c.close()
    except Exception as e:
        logs.get("job").error("récupération des jobs interrompus : %s", e)


if __name__ == "__main__":
    logs.setup()  # vague 3 P4 : régime de logs unique (stdout + mlm.log)
    log = logs.get("main")
    _recuperer_jobs_interrompus()
    # Tâche nocturne (scan rapide → hash → DR) : planifiée avant le serveur
    # HTTP pour tourner même sans aucune requête manuelle. Un échec de
    # planification ne doit jamais empêcher le démarrage de l'app.
    try:
        taches.planifier()
    except Exception as e:
        log.error("planification de l'indexation nocturne impossible : %s", e)
    # Vague 2 P2.1 : pas de mot de passe = pas d'exposition LAN. Sans
    # MLM_PASSWORD, l'application n'écoute que sur 127.0.0.1 (tunnel SSH) ;
    # le mapping de ports du compose devient alors inopérant depuis le LAN.
    host = "0.0.0.0" if auth.actif() else "127.0.0.1"
    if not auth.actif():
        log.warning("MLM_PASSWORD non defini -> ecoute 127.0.0.1 seulement "
                    "(vague 2 P2.1 : pas de mot de passe = pas d'accès LAN)")
    log.info("démarrage : host=%s port=%s (auth %s)",
             host, config.PORT, "active" if auth.actif() else "desactivee")
    uvicorn.run("mlm.app:app", host=host, port=config.PORT, log_level="warning")