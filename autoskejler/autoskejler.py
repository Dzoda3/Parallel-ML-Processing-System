import os
import time
import requests
from kubernetes import client, config
from kubernetes.config.config_exception import ConfigException

PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL", "http://prometheus-server.default.svc.cluster.local:80/api/v1/query")
STATEFULSET_IME = "trening-servis"
NAMESPACE = "default"
APP_LABEL = os.environ.get("APP_LABEL", "trening")

MIN_REPLIKA = int(os.environ.get("MIN_REPLIKA", 1))
MAX_REPLIKA = int(os.environ.get("MAX_REPLIKA", 4))
INTERVAL = float(os.environ.get("INTERVAL", 30))
POCETNO_CEKANJE = float(os.environ.get("POCETNO_CEKANJE", 90)) 

DONJI_PRAG = float(os.environ.get("DONJI_PRAG", 300))
GORNJI_PRAG = float(os.environ.get("GORNJI_PRAG", 400))
PAUZA_SKALIRANJE_GORE = float(os.environ.get("PAUZA_SKALIRANJE_GORE", 90))
PAUZA_SKALIRANJE_DOLE = float(os.environ.get("PAUZA_SKALIRANJE_DOLE", 240))

CPU_VISOK_PRAG = float(os.environ.get("CPU_VISOK_PRAG", 0.85))
CPU_NIZAK_PRAG = float(os.environ.get("CPU_NIZAK_PRAG", 0.45))
RAM_VISOK_PRAG = float(os.environ.get("RAM_VISOK_PRAG", 0.85))
RAM_NIZAK_PRAG = float(os.environ.get("RAM_NIZAK_PRAG", 0.45))

VELICINA_PROZORA = int(os.environ.get("VELICINA_PROZORA", 5))
POTREBNE_NISKE_SERIJE = int(os.environ.get("POTREBNE_NISKE_SERIJE", 3))
WARMUP = float(os.environ.get("WARMUP", 90))

def dohvati_metriku(upit):
    odgovor = requests.get(PROMETHEUS_URL, params={"query": upit}, timeout=10)
    odgovor.raise_for_status()
    podaci = odgovor.json()

    if podaci.get("status") == "success" and podaci["data"]["result"]:
        return float(podaci["data"]["result"][0]["value"][1])
    return None

def osvezi_istoriju(istorija, vrednost):
    if vrednost is None:
        return istorija
    istorija.append(vrednost)
    if len(istorija) > VELICINA_PROZORA:
        istorija.pop(0)
    return istorija

def prosek(istorija):
    if not istorija:
        return None
    return sum(istorija) / len(istorija)

def broj_pending_podova(core_v1):
    podovi = core_v1.list_namespaced_pod(namespace=NAMESPACE, label_selector=f"app={APP_LABEL}", field_selector="status.phase=Pending")
    return len(podovi.items)

def dohvati_stanje_replika(apps_v1):
    stanje = apps_v1.read_namespaced_stateful_set(STATEFULSET_IME, NAMESPACE)
    zeljene_replike = stanje.spec.replicas or 0
    spremne_replike = stanje.status.ready_replicas or 0
    return zeljene_replike, spremne_replike



def odredi_korak_za_skaliranje_gore(prosecna_propusnost, prosecna_cpu, prosecna_ram, trenutne_replike):
    deficit_propusnosti = 0.0
    if prosecna_propusnost is not None and DONJI_PRAG > 0:
        deficit_propusnosti = max((DONJI_PRAG - prosecna_propusnost) / DONJI_PRAG, 0.0)

    visak_cpu = max(prosecna_cpu - CPU_VISOK_PRAG, 0.0)
    visak_ram = max(prosecna_ram - RAM_VISOK_PRAG, 0.0)
    
    opterecenje = max(visak_cpu, visak_ram)

    if deficit_propusnosti >= 0.25 or opterecenje >= 0.10:
        return min(2, MAX_REPLIKA - trenutne_replike)
    
    return 1


def skaliraj_replike(apps_v1, trenutne_replike, nove_replike):
    if nove_replike == 1:
        print(f"Skaliranje sa {trenutne_replike} na {nove_replike} repliku")
    else: 
        print(f"Skaliranje sa {trenutne_replike} na {nove_replike} replike")
    
    telo = {"spec": {"replicas": nove_replike}}
    apps_v1.patch_namespaced_stateful_set_scale(name=STATEFULSET_IME, namespace=NAMESPACE, body=telo)



def main():
    try:
        config.load_incluster_config()
    except ConfigException:
        config.load_kube_config()

    apps_v1 = client.AppsV1Api()
    core_v1 = client.CoreV1Api()
    
    print(f"Inicijalno pauziranje od {POCETNO_CEKANJE} sekundi pre obrade skaliranja")
    time.sleep(POCETNO_CEKANJE)

    poslednje_skaliranje_gore = 0.0
    poslednje_skaliranje_dole = 0.0
    niska_serija = 0
    ceka_warmup = False
    spremno_od = None

    istorija_propusnosti = []
    istorija_cpu = []
    istorija_ram = []
    istorija_disk = []
    istorija_mreza = []

    while True:
        try:
            propusnost = dohvati_metriku("sum(trening_stavke_po_sekundi)")
            cpu_upotreba = dohvati_metriku('1 - avg(rate(node_cpu_seconds_total{mode="idle"}[2m]))')
            ram_upotreba = dohvati_metriku('1 - (sum(node_memory_MemAvailable_bytes) / sum(node_memory_MemTotal_bytes))')
            disk_upotreba = dohvati_metriku('1 - (sum(node_filesystem_avail_bytes{fstype!~"tmpfs|ramfs"}) / sum(node_filesystem_size_bytes{fstype!~"tmpfs|ramfs"}))')
            mreza_upotreba = dohvati_metriku('sum(rate(node_network_receive_bytes_total{device!="lo"}[2m])) + sum(rate(node_network_transmit_bytes_total{device!="lo"}[2m]))')
            kontekst_prekidi = dohvati_metriku('rate(node_context_switches_total[2m])') 
            broj_jezgara = dohvati_metriku('count(node_cpu_seconds_total{mode="idle"})')
            broj_niti = dohvati_metriku('node_load1')

        except (requests.RequestException, KeyError, TypeError, ValueError) as greska:
            print(f"Greška prilikom dohvatanja metrika: {greska}")
            time.sleep(INTERVAL)
            continue

        istorija_propusnosti = osvezi_istoriju(istorija_propusnosti, propusnost)
        istorija_cpu = osvezi_istoriju(istorija_cpu, cpu_upotreba)
        istorija_ram = osvezi_istoriju(istorija_ram, ram_upotreba)
        istorija_disk = osvezi_istoriju(istorija_disk, disk_upotreba)
        istorija_mreza = osvezi_istoriju(istorija_mreza, mreza_upotreba)

        prosecna_propusnost = prosek(istorija_propusnosti)
        prosecna_cpu = prosek(istorija_cpu)
        prosecna_ram = prosek(istorija_ram)
        prosecni_disk = prosek(istorija_disk)
        prosecna_mreza = prosek(istorija_mreza)

        if prosecna_propusnost is None or prosecna_cpu is None or prosecna_ram is None:
            print("Nedostaje metrika, autoskejler ceka sledeci ciklus")
            time.sleep(INTERVAL)
            continue

        trenutne_replike, spremne_replike = dohvati_stanje_replika(apps_v1)
        pending_podovi = broj_pending_podova(core_v1)
        sada = time.time()
        
        if spremne_replike < trenutne_replike:
            ceka_warmup = True
            spremno_od = None
            niska_serija = 0
            istorija_propusnosti, istorija_cpu, istorija_ram, istorija_disk, istorija_mreza = [], [], [], [], []
            print(f"Ceka se stabilizacija nakon prethodnog skaliranja: spremni {spremne_replike}/{trenutne_replike}")
            time.sleep(INTERVAL)
            continue

        if ceka_warmup:
            if spremno_od is None:
                spremno_od = sada
                niska_serija = 0
                istorija_propusnosti, istorija_cpu, istorija_ram, istorija_disk, istorija_mreza = [], [], [], [], []
                print(f"Spremni podovi ({spremne_replike}/{trenutne_replike}), pokrece se warmup od {WARMUP}s")
                time.sleep(INTERVAL)
                continue

            proteklo = sada - spremno_od
            if proteklo < WARMUP:
                print(f"Warmup u toku: {proteklo:.0f}/{WARMUP:.0f}s")
                time.sleep(INTERVAL)
                continue

            ceka_warmup = False
            spremno_od = None
            niska_serija = 0
            istorija_propusnosti, istorija_cpu, istorija_ram, istorija_disk, istorija_mreza = [], [], [], [], []
            print("Warmup zavrsen")
            time.sleep(INTERVAL)
            continue

        visoko_opterecenje = prosecna_cpu >= CPU_VISOK_PRAG or prosecna_ram >= RAM_VISOK_PRAG
        niska_propusnost = prosecna_propusnost < DONJI_PRAG
        stabilno_stanje = (prosecna_propusnost > GORNJI_PRAG and prosecna_cpu <= CPU_NIZAK_PRAG and prosecna_ram <= RAM_NIZAK_PRAG)

        if stabilno_stanje:
            niska_serija += 1
        else:
            niska_serija = 0

        prikaz_diska = f"{prosecni_disk*100:.1f}%" if prosecni_disk else "N/A"
        prikaz_mreze = f"{prosecna_mreza/1024/1024:.2f} MB/s" if prosecna_mreza else "N/A"
        prikaz_prekida = f"{kontekst_prekidi:.2f}/s" if kontekst_prekidi else "N/A"
        print(f"Propusnost: {prosecna_propusnost:.2f} | CPU: {prosecna_cpu*100:.1f}% (Broj jezgara: {broj_jezgara:02.2f} / Broj niti: {broj_niti}) | RAM: {prosecna_ram*100:.1f}% | Disk: {prikaz_diska} | Mreza: {prikaz_mreze} | Prekidi OS-a: {prikaz_prekida} | replike: {trenutne_replike}")

        if (niska_propusnost or visoko_opterecenje) and trenutne_replike < MAX_REPLIKA:
            if pending_podovi > 0:
                print("Postoje pending podovi, ceka se cloud")
            elif sada - poslednje_skaliranje_gore >= PAUZA_SKALIRANJE_GORE:
                korak = odredi_korak_za_skaliranje_gore(prosecna_propusnost, prosecna_cpu, prosecna_ram, trenutne_replike)

                if korak > 0:
                    nove_replike = trenutne_replike + korak
                    skaliraj_replike(apps_v1, trenutne_replike, nove_replike)
                    poslednje_skaliranje_gore = sada
                    ceka_warmup = True
                    spremno_od = None

                    prosecna_propusnost, prosecna_cpu, prosecna_ram, prosecni_disk, prosecna_mreza = None, None, None, None, None
                    istorija_propusnosti, istorija_cpu, istorija_ram, istorija_disk, istorija_mreza = [], [], [], [], []

        elif (niska_serija >= POTREBNE_NISKE_SERIJE and pending_podovi == 0 and trenutne_replike > MIN_REPLIKA and sada - poslednje_skaliranje_dole >= PAUZA_SKALIRANJE_DOLE):
            skaliraj_replike(apps_v1, trenutne_replike, trenutne_replike - 1)
            poslednje_skaliranje_dole = sada
            niska_serija = 0
            ceka_warmup = True
            spremno_od = None

            prosecna_propusnost, prosecna_cpu, prosecna_ram, prosecni_disk, prosecna_mreza = None, None, None, None, None
            istorija_propusnosti, istorija_cpu, istorija_ram, istorija_disk, istorija_mreza = [], [], [], [], []
            
        time.sleep(INTERVAL)

if __name__ == "__main__":
    main()