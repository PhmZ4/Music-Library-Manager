"""MLM — point d'entrée du conteneur."""
import uvicorn
from . import config, db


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
            print(f"[mlm] {n} job(s) interrompu(s) passé(s) en 'echec' au démarrage", flush=True)
        c.close()
    except Exception as e:
        print(f"[mlm] récupération des jobs interrompus : {e}", flush=True)


if __name__ == "__main__":
    _recuperer_jobs_interrompus()
    uvicorn.run("mlm.app:app", host="0.0.0.0", port=config.PORT, log_level="info")
