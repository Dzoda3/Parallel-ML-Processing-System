import os
import signal
import sys
import time
import torch
import torch.nn as nn
import torch.optim as optim
import torchvision
import torchvision.transforms as transforms
from torch.utils.data.distributed import DistributedSampler
from torch.nn.parallel import DistributedDataParallel as DDP
from prometheus_client import start_http_server, Gauge

BRZINA_TRENIRANJA = Gauge('trening_stavke_po_sekundi', 'Propusnost u stavkama po sekundi')
VREME_UCITAVANJA = Gauge('vreme_ucitavanja', 'Vreme ucitavanja podataka po seriji')
FORWARD_VREME = Gauge('forward_vreme', 'Vreme forward pass-a po seriji')
BACKWARD_VREME = Gauge('backward_vreme', 'Vreme backward pass-a i sinhronizacije po seriji')

EPOHA_ACCURACY = Gauge('accuracy', 'Vreme backward pass-a i sinhronizacije po seriji')
EPOHA_LOSS = Gauge('loss', 'Vreme backward pass-a i sinhronizacije po seriji')

def obradi_pocetno_vreme(rang):
    os.makedirs(os.path.dirname("/checkpoint/pocetno_vreme.txt"), exist_ok=True)
    
    if rang == 0 and not os.path.exists("/checkpoint/pocetno_vreme.txt"):
        vreme = time.time()
        with open("/checkpoint/pocetno_vreme.txt", "w") as f:
            f.write(str(vreme))
            
    torch.distributed.barrier()
    
    with open("/checkpoint/pocetno_vreme.txt", "r") as f:
        vreme_pocetka = float(f.read().strip())
        
    return vreme_pocetka

def setup_ddp():
    torch.distributed.init_process_group(backend="gloo") # nccl za GPU
    rang = torch.distributed.get_rank()
    # torch.cuda.set_device(rang) # Ako se koristi GPU
    return rang

def ciscenje():
    torch.distributed.destroy_process_group()

def obradi_sigterm(signum, frame):
    print("Primljen SIGTERM")
    ciscenje()
    sys.exit(0)

def dohvati_ucitavac():
    transformacija = transforms.Compose([
        transforms.ToTensor(),
        transforms.Normalize((0.5,), (0.5,))
    ])

    podaci = torchvision.datasets.MNIST(root='./data', train=True, download=True, transform=transformacija)
    sempler = DistributedSampler(podaci, shuffle=True)
    ucitavac = torch.utils.data.DataLoader(podaci, batch_size=256, sampler=sempler, num_workers=2)
    return ucitavac, sempler

def main():
    signal.signal(signal.SIGTERM, obradi_sigterm)
    rang = setup_ddp()
    pocetno_vreme = obradi_pocetno_vreme(rang)
    
    start_http_server(8000)
    print("Prometheus metrics server zapocet na 8000")

    model = torchvision.models.resnet18(num_classes=10)
    model.conv1 = nn.Conv2d(1, 64, kernel_size=7, stride=2, padding=3, bias=False)  
    # model.to(rang) # Ako se koristi GPU
    
    # ddp_model = DDP(model, device_ids=[rang]) # Ako se koristi GPU
    ddp_model = DDP(model)

    mera_greske = nn.CrossEntropyLoss()
    optimizer = optim.SGD(ddp_model.parameters(), lr=0.01, momentum=0.9)
    
    pocetna_epoha = 0
    checkpoint_putanja = "/checkpoint/checkpoint.pt"
    if os.path.exists(checkpoint_putanja):
        checkpoint = torch.load(checkpoint_putanja, map_location='cpu')
        ddp_model.load_state_dict(checkpoint['model_stanje'])
        optimizer.load_state_dict(checkpoint['optimizer_stanje'])
        pocetna_epoha = checkpoint['epoha'] + 1
        print(f"Nastavljanje od epohe {pocetna_epoha}")

    ucitavac, sempler = dohvati_ucitavac()

    for epoha in range(pocetna_epoha, 3):
        sempler.set_epoch(epoha)
        ddp_model.train()
        vreme_epohe = time.time()
        
        procesuirane_stavke = 0
        vreme = time.time()
        pocetak_ciklusa = time.perf_counter()

        epoha_ukupna_greska = 0.0
        epoha_ukupno_tacnih = 0
        epoha_ukupno_stavki = 0

        for serija, (ulazi, ciljevi) in enumerate(ucitavac):
            VREME_UCITAVANJA.set(time.perf_counter() - pocetak_ciklusa)
            # ulazi, ciljevi = ulazi.to(rang), ciljevi.to(rang) # Ako se koristi GPU
            
            forward_pocetak = time.perf_counter()
            optimizer.zero_grad()
            predvidjavnja = ddp_model(ulazi)
            greska = mera_greske(predvidjavnja, ciljevi)
            FORWARD_VREME.set(time.perf_counter() - forward_pocetak)

            _, predvidjene_klase = torch.max(predvidjavnja, 1)
            
            epoha_ukupna_greska += greska.item() * ulazi.size(0)
            epoha_ukupno_tacnih += (predvidjene_klase == ciljevi).sum().item()
            epoha_ukupno_stavki += ulazi.size(0)

            backward_pocetak = time.perf_counter()
            greska.backward()
            optimizer.step()
            BACKWARD_VREME.set(time.perf_counter() - backward_pocetak)
            
            procesuirane_stavke += ulazi.size(0)
            
            if serija % 20 == 0:
                proslo = time.time() - vreme
                propusnost = procesuirane_stavke / proslo
                
                BRZINA_TRENIRANJA.set(propusnost)

                print(f"Epoha: {epoha} | Serija: {serija} | Propusnost: {propusnost:.2f} stavki/sekundi")
                vreme = time.time()
                procesuirane_stavke = 0

            pocetak_ciklusa = time.perf_counter()

        prosecna_tacnost_epohe = epoha_ukupno_tacnih / epoha_ukupno_stavki
        prosecna_greska_epohe = epoha_ukupna_greska / epoha_ukupno_stavki
        
        EPOHA_ACCURACY.set(prosecna_tacnost_epohe)
        EPOHA_LOSS.set(prosecna_greska_epohe)

        if rang == 0:
            os.makedirs(os.path.dirname(checkpoint_putanja), exist_ok=True)
            torch.save({
                'epoha': epoha,
                'model_stanje': ddp_model.state_dict(),
                'optimizer_stanje': optimizer.state_dict(),
            }, checkpoint_putanja)
            print(f"Sacuvan checkpoint za epohu {epoha}")
        
        print(f"Accuracy: {prosecna_tacnost_epohe:.2f}, Loss: {prosecna_greska_epohe:.2f}")
        print(f"Vreme potrebno za epohu {epoha} je {(time.time() - vreme_epohe):.2f}s")
        print(f"Vreme potrebno od pocetka: {(time.time() - pocetno_vreme):.2f}s")

    ciscenje()

if __name__ == "__main__":
    main()