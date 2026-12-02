#!/usr/bin/env python3
"""pxtarkistus – komentorivikäyttöliittymä.

Esimerkit:

    python aja.py kartoita
    python aja.py kartoita --juuri Henkiloasiakkaiden_tuloverot
    python aja.py muuttujat --taulu Henkiloasiakkaiden_tuloverot/lopulliset/alue/tulot_102.px
    python aja.py erat --taulu Henkiloasiakkaiden_tuloverot/lopulliset/alue/tulot_102.px --haku palkka
    python aja.py tarkista --joukko kaikki --vuodet kaikki
    python aja.py tarkista --joukko henkilo_yleisesti --verovuosi 2024
    python aja.py tarkista --joukko henkilo_kaikki,henkilo_yel --tarkistukset ristiin,aikasarja
    python aja.py tarkista --joukko henkilo_kaikki --tuore
    python aja.py vertaa raportit/edellinen.xlsx raportit/uusin.xlsx

Asennettuna sama toimii komennolla `pxtarkistus` ilman `python aja.py` -alkua.
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
from pathlib import Path
from typing import Any, Sequence

import pandas as pd
import yaml

from pxtarkistus import __version__
from pxtarkistus.inventaario import KiinnitysVirhe, jaetut_erat, tunnista_roolit
from pxtarkistus.kuittaukset import (
    Kuittaus,
    KuittausVirhe,
    lataa_tiedostosta,
    lue_kuittaukset,
)
from pxtarkistus.kuittaukset import huomautukset as kuittaushuomautukset
from pxtarkistus.kuittaukset import sovella as sovella_kuittaukset
from pxtarkistus.kuittaukset import yhteenveto as kuittausyhteenveto
from pxtarkistus.pxclient import PxWebAsiakas
from pxtarkistus.raportti import aikaleima, kirjoita_excel, konsoliyhteenveto, tiivista_raportti
from pxtarkistus.tarkistukset import (
    Toleranssi,
    havainnot_kehykseksi,
    tarkista_aikasarja,
    tarkista_alueet,
    tarkista_erahierarkia,
    tarkista_osasummat,
    tarkista_ristiin,
)
from pxtarkistus.vertailu import (
    kirjoita_vertailu,
    konsolivertailu,
    lue_havainnot,
    vertaa,
)

PAKETTIJUURI = Path(__file__).resolve().parent.parent


def _juuri() -> Path:
    """Hakemisto, johon suhteelliset polut osuvat.

    Työhakemisto, jos siinä on asetukset.yaml – muuten hakemisto, jossa paketti
    on (kehityskäytössä repon juuri). Näin `python aja.py` repon juuresta ja
    asennettu `pxtarkistus`-komento omassa työkansiossa toimivat samoin, eivätkä
    raportit päädy asennushakemistoon.
    """
    if (Path.cwd() / "asetukset.yaml").exists():
        return Path.cwd()
    return PAKETTIJUURI


JUURI = _juuri()


class JoukkoVirhe(RuntimeError):
    """Joukkoa ei voitu tarkistaa; muut joukot ajetaan silti."""


def lataa_asetukset(polku: Path | str) -> dict[str, Any]:
    p = Path(polku)
    if p.is_absolute():
        kokeillut = [p]
    else:
        kokeillut = [Path.cwd() / p, JUURI / p, PAKETTIJUURI / p]
    for ehdokas in kokeillut:
        if ehdokas.exists():
            return yaml.safe_load(ehdokas.read_text(encoding="utf-8")) or {}
    paikat = "\n  ".join(str(e) for e in dict.fromkeys(kokeillut))
    raise SystemExit(f"Asetustiedostoa ei löydy. Kokeiltiin:\n  {paikat}")


def tee_asiakas(a: dict[str, Any], tuore: bool = False) -> PxWebAsiakas:
    return PxWebAsiakas(
        palvelin=a.get("palvelin", "https://vero2.stat.fi/PXWeb/api/v1/fi"),
        tietokanta=a.get("tietokanta", "Vero"),
        valimuisti_hakemisto=JUURI / a.get("valimuisti", ".pxvalimuisti"),
        valimuisti_tuntia=float(a.get("valimuisti_tuntia", 168)),
        tauko_s=float(a.get("tauko_s", 1.0)),
        max_solut=int(a.get("max_solut", 40000)),
        aikakatkaisu_s=float(a.get("aikakatkaisu_s", 300)),
        listaus_valimuisti_tuntia=float(a.get("listaus_valimuisti_tuntia", 1)),
        ilman_paivitysaikaa_tuntia=float(a.get("ilman_paivitysaikaa_tuntia", 12)),
        tuore=tuore,
    )


def lataa_kuittaukset(args, a: dict[str, Any]) -> list[Kuittaus]:
    """Kuittaukset valitsimesta, asetuksista tai oletustiedostosta.

    Järjestys: --kuittaukset, asetusten `kuittaukset` (polku tai lista) ja
    lopuksi kuittaukset.yaml työhakemistossa, jos sellainen on.
    """
    valinta = getattr(args, "kuittaukset", None)
    try:
        if valinta:
            p = Path(valinta)
            if not p.is_absolute():
                p = JUURI / p
            if not p.exists():
                raise SystemExit(f"Kuittaustiedostoa ei löydy: {p}")
            return lataa_tiedostosta(p)
        asetettu = a.get("kuittaukset")
        if isinstance(asetettu, str):
            return lataa_tiedostosta(JUURI / asetettu)
        if asetettu:
            return lue_kuittaukset(asetettu, lahde="asetukset.yaml")
        oletus = JUURI / "kuittaukset.yaml"
        return lataa_tiedostosta(oletus) if oletus.exists() else []
    except KuittausVirhe as e:
        raise SystemExit(f"Kuittaukset: {e}")


# ----------------------------------------------------------------- komennot


def komento_kartoita(args, a: dict[str, Any]) -> int:
    asiakas = tee_asiakas(a, getattr(args, "tuore", False))
    taulut = asiakas.kartoita(args.juuri or "")
    df = pd.DataFrame(
        [{"polku": t.polku, "otsikko": t.otsikko, "paivitetty": t.paivitetty} for t in taulut]
    )
    tuloste = Path(args.tuloste) if args.tuloste else JUURI / "taulut.csv"
    df.to_csv(tuloste, index=False, encoding="utf-8-sig", sep=";")
    print(f"Kartoitettu {len(df)} taulua -> {tuloste}")
    for t in taulut[:25]:
        print(f"  {t.polku}\n      {t.otsikko}")
    if len(taulut) > 25:
        print(f"  ... ja {len(taulut) - 25} muuta")
    return 0


def komento_muuttujat(args, a: dict[str, Any]) -> int:
    asiakas = tee_asiakas(a, getattr(args, "tuore", False))
    meta = asiakas.metatiedot(args.taulu)
    roolit = tunnista_roolit(meta, a.get("luokitukset"))
    print(f"{meta.polku}\n{meta.otsikko}\n")
    for m in meta.muuttujat:
        rooli = (
            "aika" if roolit.aika and m.koodi == roolit.aika.koodi
            else "erä" if roolit.era and m.koodi == roolit.era.koodi
            else "tunnusluku" if roolit.tunnusluku and m.koodi == roolit.tunnusluku.koodi
            else "luokittelu"
        )
        print(f"  {m.koodi:<20} ({rooli:<10}) {len(m.arvot):>5} arvoa")
        naytteet = ", ".join(f"{k}={t}" for k, t in list(zip(m.arvot, m.arvotekstit))[:6])
        print(f"      {naytteet}")
        l = roolit.luokittelu(m.koodi)
        if l:
            print(f"      Yhteensä-arvo: {l.yhteensa or 'EI TUNNISTETTU'}")
            for o in l.ositukset:
                laatu = "päätelty" if o.paateltu else "asetuksista"
                print(f"      Ositus '{o.nimi}' ({laatu}): {len(o.koodit)} luokkaa")
    return 0


def komento_erat(args, a: dict[str, Any]) -> int:
    asiakas = tee_asiakas(a, getattr(args, "tuore", False))
    meta = asiakas.metatiedot(args.taulu)
    roolit = tunnista_roolit(meta, a.get("luokitukset"))
    if not roolit.era:
        print("Taulusta ei tunnistettu erämuuttujaa")
        return 1
    haku = (args.haku or "").lower()
    n = 0
    for koodi, teksti in zip(roolit.era.arvot, roolit.era.arvotekstit):
        if haku and haku not in teksti.lower() and haku not in koodi.lower():
            continue
        print(f"  {koodi:<24} {teksti}")
        n += 1
    print(f"\n{n} erää" + (f" hakusanalla '{args.haku}'" if haku else ""))
    return 0


SUODINAVAIMET = ("otsikko", "otsikko_ei")


def otsikko_kelpaa(otsikko: str, suodin: dict[str, Any]) -> bool:
    """Taulun otsikko vs. joukon rajaus (säännölliset lausekkeet, kirjainkoko ei väliä).

    Perusjoukko luetaan otsikosta: kansiossa 19 osa tauluista on
    "Yleisesti verovelvollisten …", vaikka kansio muuten kattaa kaikki
    verovelvolliset.
    """
    import re as _re

    if suodin.get("otsikko") and not _re.search(suodin["otsikko"], otsikko, _re.IGNORECASE):
        return False
    if suodin.get("otsikko_ei") and _re.search(suodin["otsikko_ei"], otsikko, _re.IGNORECASE):
        return False
    return True


def laajenna_joukko(asiakas: PxWebAsiakas, nimi: str, joukko: dict[str, Any]) -> list[tuple[str, dict[str, str], dict[str, Any]]]:
    """Joukon taulut: (polku, kiinnitykset).

    Joukko voi luetella taulut suoraan (`taulut`) tai kansioina (`kansiot`),
    jolloin kaikki kansion taulut alikansioineen otetaan mukaan – myös
    verovuosikohtaiset alikansiot. Taulun voi antaa sanakirjana
    {polku, kiinnita: {muuttuja: arvo}}, jolloin muuttuja rajataan arvoon
    Yhteensä-arvon sijaan. `ohita` on lista säännöllisiä lausekkeita.
    """
    import re as _re

    yleinen = {k: joukko.get(k) for k in SUODINAVAIMET if joukko.get(k)}

    def suodin(kohta: Any) -> dict[str, Any]:
        oma = {k: kohta.get(k) for k in SUODINAVAIMET if isinstance(kohta, dict) and kohta.get(k)}
        return {**yleinen, **oma}

    tulos: list[tuple[str, dict[str, str], dict[str, Any]]] = []
    for t in joukko.get("taulut", []) or []:
        if isinstance(t, dict):
            tulos.append((t["polku"], dict(t.get("kiinnita") or {}), suodin(t)))
        else:
            tulos.append((str(t), {}, suodin(None)))
    for k in joukko.get("kansiot", []) or []:
        if isinstance(k, dict):
            kiinnita = dict(k.get("kiinnita") or {})
            kansio = k["polku"]
        else:
            kiinnita, kansio = {}, str(k)
        for taulu in asiakas.kartoita(kansio):
            tulos.append((taulu.polku, kiinnita, suodin(k)))
    ohita = [_re.compile(x) for x in (joukko.get("ohita") or [])]
    nahty: set[tuple[str, str]] = set()
    siistitty = []
    for polku, kiinnita, suod in tulos:
        avain = (polku, repr(sorted(kiinnita.items())))
        if avain in nahty or any(o.search(polku) for o in ohita):
            continue
        nahty.add(avain)
        siistitty.append((polku, kiinnita, suod))
    return siistitty


UUSIN = ("", "uusin", "viimeisin", "tuorein")


def ratkaise_verovuosi(pyydetty: str | None, roolit: Sequence[Any]) -> str:
    """Palauttaa tarkistettavan verovuoden.

    Arvo "uusin" (oletus) valitsee joukon tauluista tuoreimman julkaistun
    vuoden, joten uuden verovuoden tultua asetuksia ei tarvitse muuttaa.
    Nimetty vuosi palautetaan sellaisenaan; jos mikään taulu ei sisällä sitä,
    siitä varoitetaan.
    """
    vuodet = sorted(
        {str(v) for r in roolit for v in r.aika.arvot if re.fullmatch(r"\d{4}", str(v))}
    )
    arvo = str(pyydetty or "").strip()
    if arvo.lower() in UUSIN:
        if not vuodet:
            raise JoukkoVirhe("Tauluista ei löytynyt yhtään verovuotta")
        print(f"Tuorein julkaistu verovuosi: {vuodet[-1]}")
        return vuodet[-1]
    if vuodet and arvo not in vuodet:
        print(f"  HUOM: verovuotta {arvo} ei löydy joukon tauluista (julkaistu: {vuodet[0]}–{vuodet[-1]})")
    return arvo


def kiinnita_uusimpaan(meta: Any, kiinnita: dict[str, str], muuttujat: Sequence[str]) -> dict[str, str]:
    """Kiinnittää luetellut muuttujat uusimpaan arvoonsa.

    Esim. taulu alue_999 julkaisee samat luvut usean vuoden alueluokituksella
    (muuttuja "Alueluokitusten vuosi"). Muuttujalla ei ole Yhteensä-arvoa, joten
    ilman kiinnitystä koko taulu jäisi tarkistamatta. Uusin luokitus vastaa
    muiden aluetaulujen kuntajakoa. Muuttujan voi antaa koodina tai tekstinä;
    joukon oma kiinnitys menee edelle.
    """
    nimet = {str(n).strip().lower() for n in muuttujat}
    if not nimet:
        return kiinnita
    tulos = dict(kiinnita)
    for m in meta.muuttujat:
        if m.koodi in tulos or not m.arvot:
            continue
        if m.koodi.strip().lower() not in nimet and m.teksti.strip().lower() not in nimet:
            continue
        if all(re.fullmatch(r"\d+", str(v)) for v in m.arvot):
            tulos[m.koodi] = max(m.arvot, key=int)
        else:
            tulos[m.koodi] = m.arvot[-1]
    return tulos


def _polku_joukolle(pohja: str | None, joukko: str) -> str | None:
    if not pohja:
        return None
    return pohja.replace("{joukko}", joukko)


def aja_joukko(
    args,
    a: dict[str, Any],
    asiakas: PxWebAsiakas,
    nimi: str,
    kuittaussaannot: Sequence[Kuittaus] = (),
) -> tuple[pd.DataFrame, dict[str, pd.DataFrame], dict[str, Any], pd.DataFrame]:
    joukko = a["joukot"][nimi]
    tunnusluvut = args.tunnusluvut.split(",") if args.tunnusluvut else a.get("tunnusluvut", ["Sum", "N"])
    valitut = [
        t.strip()
        for t in (args.tarkistukset or a.get("tarkistukset") or "ristiin,osasummat,aikasarja,erahierarkia").split(",")
    ]
    # Näkymävertailussa myös keskiarvo ja mediaani: ne eivät ole additiivisia,
    # mutta koko maan tasolla niiden pitää olla samat joka näkymässä.
    ristiin_tl = (a.get("ristiin") or {}).get("tunnusluvut") or tunnusluvut

    print(f"\n=== Joukko {nimi}: {joukko.get('kuvaus','')}")
    taulut = laajenna_joukko(asiakas, nimi, joukko)
    print(f"Luetaan {len(taulut)} taulun metatiedot ...")
    roolit = []
    ohitetut: list[str] = []
    rajatut = 0
    pois_muuttujat = set(a.get("ohita_muuttujat") or [])
    pois_muuttujan_takia = 0
    for polku, kiinnita, suod in taulut:
        meta = asiakas.metatiedot(polku)
        if not otsikko_kelpaa(meta.otsikko, suod):
            rajatut += 1
            continue
        if pois_muuttujat & {m.koodi for m in meta.muuttujat}:
            pois_muuttujan_takia += 1
            continue
        kiinnita = kiinnita_uusimpaan(meta, kiinnita, a.get("kiinnita_uusimpaan") or [])
        try:
            r = tunnista_roolit(meta, a.get("luokitukset"), kiinnita)
        except KiinnitysVirhe as e:
            ohitetut.append(str(e))
            continue
        if not (r.era and r.tunnusluku and r.aika):
            ohitetut.append(f"{polku}: ei tunnistettua erä-, aika- tai tunnuslukumuuttujaa")
            continue
        roolit.append(r)
    if rajatut:
        print(f"  {rajatut} taulua rajattu pois otsikon perusteella (eri perusjoukko)")
    if pois_muuttujan_takia:
        print(
            f"  {pois_muuttujan_takia} taulua ohitettu muuttujan perusteella "
            f"({', '.join(sorted(pois_muuttujat))}; asetus ohita_muuttujat)"
        )
    for o in ohitetut:
        print(f"  ohitettu – {o}")
    if not roolit:
        raise JoukkoVirhe(f"Joukossa {nimi} ei ole tarkistettavia tauluja")
    verovuosi = ratkaise_verovuosi(args.verovuosi or a.get("verovuosi", "uusin"), roolit)

    if args.erat_tiedosto:
        erat = [r.strip() for r in Path(args.erat_tiedosto).read_text(encoding="utf-8").splitlines() if r.strip()]
        ristiin_erat = erat
    else:
        # Näkymävertailuun kelpaavat vain vähintään kahdessa taulussa olevat
        # erät (muuten ei ole mihin verrata). Muut tarkistukset (osasummat,
        # aikasarja, erähierarkia) koskevat jokaista erää, myös vain yhdessä
        # taulussa julkaistuja.
        erat = jaetut_erat(roolit, vahintaan=1)
        ristiin_erat = jaetut_erat(roolit, vahintaan=2 if len(roolit) > 1 else 1)
    if not erat:
        raise JoukkoVirhe(
            f"Joukon {nimi} tauluilla ei ole yhtään tilastoerää. "
            "Tarkista joukon taulut tai anna erät --erat-tiedosto-valitsimella."
        )
    raja = args.max_erat or a.get("max_erat") or "kaikki"
    if str(raja).strip().lower() != "kaikki" and len(erat) > int(raja):
        print(f"Eriä {len(erat)}, rajataan {int(raja)} kattavimpaan (--max-erat muuttaa).")
        erat = erat[: int(raja)]
        ristiin_erat = [e for e in ristiin_erat if e in set(erat)]
    else:
        print(f"Tarkistetaan kaikki {len(erat)} erää ({len(ristiin_erat)} useassa taulussa).")

    tol = Toleranssi(
        absoluuttinen=float((a.get("toleranssi") or {}).get("absoluuttinen", 1.0)),
        suhteellinen=float((a.get("toleranssi") or {}).get("suhteellinen", 0.0)),
        pyoristys_per_solu=float((a.get("toleranssi") or {}).get("pyoristys_per_solu", 0.5)),
    )

    kaikki_havainnot = []
    aineistot: dict[str, pd.DataFrame] = {}

    if (args.vuodet or "").lower() == "kaikki":
        kaikki: list[str] = []
        for r in roolit:
            for v in r.aika.arvot:
                if v not in kaikki:
                    kaikki.append(v)
        ristiin_vuodet: str | list[str] = sorted(kaikki)
    else:
        ristiin_vuodet = verovuosi

    if "ristiin" in valitut and len(roolit) > 1:
        print("Tarkistus A: sama erä eri näkymissä ...")
        hav, data = tarkista_ristiin(
            asiakas, roolit, ristiin_vuodet, erat=ristiin_erat, tunnusluvut=ristiin_tl,
            toleranssi=tol, vertailutaulu=joukko.get("vertailutaulu"),
        )
        kaikki_havainnot += hav
        aineistot["ristiin"] = data

    os_kuvaus = ""
    if "osasummat" in valitut:
        os_valinta = (getattr(args, "osasummavuodet", None) or "").strip()
        if os_valinta.lower() == "kaikki":
            os_vuodet: str | list[str] = sorted({v for r in roolit for v in r.aika.arvot})
        elif os_valinta:
            os_vuodet = [v.strip() for v in os_valinta.split(",") if v.strip()]
        else:
            os_vuodet = verovuosi
        if isinstance(os_vuodet, list):
            from pxtarkistus.tarkistukset import _vuosiluettelo
            os_kuvaus = _vuosiluettelo(os_vuodet)
        print(
            "Tarkistus B: osasummat vs. Yhteensä"
            + (f" ({len(os_vuodet)} vuotta)" if isinstance(os_vuodet, list) else "")
            + " ..."
        )
        hav, data = tarkista_osasummat(
            asiakas, roolit, os_vuodet, erat=erat, tunnusluvut=tunnusluvut, toleranssi=tol,
            max_luokat=int((a.get("osasummat") or {}).get("max_luokat", 2000)),
        )
        kaikki_havainnot += hav
        aineistot["osasummat"] = data

    if "aikasarja" in valitut:
        print("Tarkistus C: aikasarjan eheys ja revisiot ...")
        as_asetukset = a.get("aikasarja") or {}
        vedos = _polku_joukolle(
            args.tilannevedos or as_asetukset.get("tilannevedos", "tilannevedokset/{joukko}.json"), nimi
        )
        hav, data, _ = tarkista_aikasarja(
            asiakas, roolit, erat=erat, tunnusluvut=tunnusluvut,
            hyppy_raja=float(as_asetukset.get("hyppy_raja", 0.30)),
            vahimmaisarvo=float(as_asetukset.get("vahimmaisarvo", 1000)),
            vahimmaisero=float(as_asetukset.get("vahimmaisero", 0)),
            tilannevedos=(JUURI / vedos) if vedos else None,
        )
        kaikki_havainnot += hav
        aineistot["aikasarja"] = data

    if "erahierarkia" in valitut:
        print("Tarkistus D: yläerä vs. alaerien summa ...")
        eh = a.get("erahierarkia") or {}
        saannot = _polku_joukolle(
            args.erahierarkia_saannot or eh.get("saannot", "saannot/erahierarkia_{joukko}.json"), nimi
        )
        hav, data = tarkista_erahierarkia(
            asiakas, roolit, verovuosi, erat=erat, toleranssi=tol,
            saannot_tiedosto=JUURI / saannot,
            vahimmaisvuodet=int(eh.get("vahimmaisvuodet", 3)),
        )
        kaikki_havainnot += hav
        aineistot["erahierarkia"] = data

    if "alueet" in valitut:
        print("Tarkistus E: kunnan luku vs. sen postinumeroalueiden summa ...")
        hav, data = tarkista_alueet(asiakas, roolit, erat=erat, tunnusluvut=tunnusluvut, toleranssi=tol)
        kaikki_havainnot += hav
        aineistot["alueet"] = data

    havainnot = havainnot_kehykseksi(kaikki_havainnot)
    if not havainnot.empty:
        havainnot.insert(0, "joukko", nimi)
    # Kuittaukset ennen yhteenvetoa: aiemmin selvitetyt havainnot siirtyvät
    # omalle välilehdelleen eivätkä sekoita lukumääriä tai paluuarvoa.
    kuitatut = pd.DataFrame()
    if kuittaussaannot and not havainnot.empty:
        havainnot, kuitatut = sovella_kuittaukset(havainnot, kuittaussaannot)
    aineistot["taulut"] = taulukooste(asiakas, roolit, havainnot)
    meta_tiedot = {
        "Joukko": f"{nimi} – {joukko.get('kuvaus','')}",
        "Verovuosi": verovuosi
        + (" (näkymävertailu koko aikasarjalta)" if isinstance(ristiin_vuodet, list) else ""),
        "Tauluja": len(roolit),
        "Rajattu otsikon perusteella": rajatut,
        "Ohitettu muuttujan perusteella": pois_muuttujan_takia,
        "Ohitettuja tauluja": len(ohitetut),
        "Tilastoeriä": len(erat),
        "Tarkistukset": ", ".join(valitut),
        "Ohjelmaversio": __version__,
        "_verovuosi": verovuosi,
    }
    if os_kuvaus:
        meta_tiedot["Osasummat vuosilta"] = os_kuvaus
    if not kuitatut.empty:
        meta_tiedot["Kuitattuja havaintoja"] = f"{len(kuitatut)} (Kuitatut-välilehti)"
    print(konsoliyhteenveto(havainnot, _nakyvat(meta_tiedot)))
    return havainnot, aineistot, meta_tiedot, kuitatut


def _aika(epoch: float) -> str:
    import datetime as _dt

    t = _dt.datetime.fromtimestamp(epoch)
    return f"{t.day}.{t.month}.{t.year} klo {t.hour}.{t.minute:02d}"


def taulukooste(asiakas: PxWebAsiakas, roolit, havainnot: pd.DataFrame) -> pd.DataFrame:
    """Joukon taulut: PxWebin päivitysaika, milloin data haettiin ja havaintojen määrä.

    Näkymien väliset erot johtuvat usein siitä, että taulut on päivitetty eri
    aikaan; tästä näkee vuosikerrat yhdellä silmäyksellä.
    """
    from pxtarkistus.tarkistukset import _pvm

    rivit = []
    kohteet = havainnot[["kohde", "vakavuus"]].astype(str) if not havainnot.empty else None
    for r in roolit:
        hk = getattr(asiakas, "hakuajat", {}).get(r.polku, [])
        rivi: dict[str, Any] = {
            "taulu": r.tunniste,
            "otsikko": r.meta.otsikko,
            "paivitetty": _pvm(asiakas.paivitysaika(r.polku), kello=True)
            if hasattr(asiakas, "paivitysaika") else "",
            "data_haettu": (
                _aika(min(hk)) if hk and _aika(min(hk)) == _aika(max(hk))
                else f"{_aika(min(hk))} – {_aika(max(hk))}" if hk else "välimuistista / ei haettu"
            ),
        }
        if kohteet is not None:
            oma = kohteet[kohteet["kohde"].str.startswith(r.tunniste)]
            for v in ("virhe", "varoitus", "huomio"):
                rivi[v] = int((oma["vakavuus"] == v).sum())
        rivit.append(rivi)
    return pd.DataFrame(rivit)


def komento_tarkista(args, a: dict[str, Any]) -> int:
    asiakas = tee_asiakas(a, getattr(args, "tuore", False))
    saannot = lataa_kuittaukset(args, a)
    joukot = a.get("joukot", {})
    if args.joukko == "kaikki":
        nimet = list(joukot)
    else:
        nimet = [j.strip() for j in args.joukko.split(",") if j.strip()]
    tuntemattomat = [n for n in nimet if n not in joukot]
    if tuntemattomat:
        raise SystemExit(
            f"Tuntematon joukko: {', '.join(tuntemattomat)}. "
            f"Vaihtoehdot: kaikki, {', '.join(joukot)}"
        )

    tol = Toleranssi(
        absoluuttinen=float((a.get("toleranssi") or {}).get("absoluuttinen", 1.0)),
        suhteellinen=float((a.get("toleranssi") or {}).get("suhteellinen", 0.0)),
        pyoristys_per_solu=float((a.get("toleranssi") or {}).get("pyoristys_per_solu", 0.5)),
    )

    kaikki_havainnot: list[pd.DataFrame] = []
    kaikki_kuitatut: list[pd.DataFrame] = []
    kaikki_aineistot: dict[str, list[pd.DataFrame]] = {}
    joukkometa: list[dict[str, Any]] = []
    epaonnistuneet: list[str] = []
    for nimi in nimet:
        try:
            havainnot, aineistot, meta, kuitatut = aja_joukko(args, a, asiakas, nimi, saannot)
        except JoukkoVirhe as e:
            print(f"!! {e} – joukko ohitettiin")
            epaonnistuneet.append(f"{nimi}: {e}")
            continue
        if not kuitatut.empty:
            kaikki_kuitatut.append(kuitatut)
        if not havainnot.empty:
            kaikki_havainnot.append(havainnot)
        for laji, df in aineistot.items():
            if df is None or df.empty:
                continue
            if len(nimet) > 1 and laji not in ("ristiin", "taulut"):
                # joukon oma raportti kirjoittaa aineiston; yhteisraporttiin
                # tarvitaan vain näkymävertailun taustaluvut
                continue
            df = df.copy()
            df.insert(0, "joukko", nimi)
            kaikki_aineistot.setdefault(laji, []).append(df)
        joukkometa.append(meta)
        if len(nimet) > 1:
            # pitkässä ajossa jokaisen joukon tulos talteen heti
            osa = (Path(args.raportti) if args.raportti else JUURI / "raportit") / (
                f"pxtarkistus_{nimi}_{meta['_verovuosi']}_{aikaleima()}.xlsx"
            )
            kirjoita_excel(osa, havainnot, aineistot, _nakyvat(meta), kuitatut=kuitatut)
            print(f"Joukon raportti: {osa}")

    havainnot = (
        pd.concat(kaikki_havainnot, ignore_index=True) if kaikki_havainnot else pd.DataFrame()
    )
    kuitatut = pd.concat(kaikki_kuitatut, ignore_index=True) if kaikki_kuitatut else pd.DataFrame()
    aineistot = {k: pd.concat(v, ignore_index=True) for k, v in kaikki_aineistot.items()}
    if not joukkometa:
        raise SystemExit("Yhtään joukkoa ei voitu tarkistaa")
    joukkovuodet = sorted({m["_verovuosi"] for m in joukkometa})
    verovuosi = "-".join(joukkovuodet)
    meta_tiedot: dict[str, Any] = {
        "Joukot": ", ".join(nimet),
        "Verovuosi": verovuosi,
        "Tauluja yhteensä": sum(m["Tauluja"] for m in joukkometa),
        "Toleranssi": (
            f"{tol.absoluuttinen:g} €/kpl, {tol.suhteellinen:.4%} vertailuarvosta, "
            f"pyöristysvara {tol.pyoristys_per_solu:g} € summattavaa solua kohden"
        ),
        "Ajettu": aikaleima(),
        "Ohjelmaversio": __version__,
    }
    for m in joukkometa:
        meta_tiedot[f"– {m['Joukko'].split(' – ')[0]}"] = (
            f"{m['Tauluja']} taulua, {m['Tilastoeriä']} erää"
            + (f", {m['Ohitettuja tauluja']} ohitettu" if m["Ohitettuja tauluja"] else "")
        )

    os_vuodet_meta = sorted({m["Osasummat vuosilta"] for m in joukkometa if m.get("Osasummat vuosilta")})
    if os_vuodet_meta:
        meta_tiedot["Osasummat vuosilta"] = "; ".join(os_vuodet_meta)
    if not kuitatut.empty:
        meta_tiedot["Kuitattuja havaintoja"] = (
            f"{len(kuitatut)} (Kuitatut-välilehti): {kuittausyhteenveto(saannot)}"
        )
    for h in kuittaushuomautukset(saannot):
        meta_tiedot[f"KUITTAUS {h.split(':')[0]}"] = h.split(": ", 1)[1]
        print(f"  Kuittaus – {h}")
    if len(nimet) > 1:
        meta_tiedot["Koko aineisto"] = "joukkokohtaisten raporttien _data_-tiedostoissa"
    for e in epaonnistuneet:
        meta_tiedot[f"OHITETTU {e.split(':')[0]}"] = e.split(": ", 1)[1]

    if len(nimet) > 1:
        print()
        print(konsoliyhteenveto(havainnot, meta_tiedot))

    tunniste = nimet[0] if len(nimet) == 1 else ("kaikki" if args.joukko == "kaikki" else "useita")
    hakemisto = Path(args.raportti) if args.raportti else JUURI / "raportit"
    tiedosto = hakemisto / f"pxtarkistus_{tunniste}_{verovuosi}_{aikaleima()}.xlsx"
    kirjoita_excel(
        tiedosto, havainnot, aineistot, meta_tiedot,
        kirjoita_aineisto=len(nimet) == 1, kuitatut=kuitatut,
    )
    print(f"\nRaportti: {tiedosto}")
    virheita = int((havainnot["vakavuus"] == "virhe").sum()) if not havainnot.empty else 0
    return 1 if virheita else 0


def _nakyvat(meta: dict[str, Any]) -> dict[str, Any]:
    """Raportille vain näytettävät kentät (alaviivalla alkavat ovat sisäisiä)."""
    return {k: v for k, v in meta.items() if not k.startswith("_")}


def komento_vertaa(args, a: dict[str, Any]) -> int:
    """Kahden raportin havainnot rinnakkain: mikä on uutta, mikä korjaantunut."""
    try:
        vanha = lue_havainnot(args.vanha)
        uusi = lue_havainnot(args.uusi)
    except (FileNotFoundError, ValueError) as e:
        print(str(e), file=sys.stderr)
        return 2
    tulokset = vertaa(vanha, uusi)
    print(konsolivertailu(tulokset))
    meta = {
        "Vanha raportti": Path(args.vanha).name,
        "Uusi raportti": Path(args.uusi).name,
        "Havaintoja vanhassa": len(vanha),
        "Havaintoja uudessa": len(uusi),
        "Uusia": len(tulokset["uudet"]),
        "Poistuneita": len(tulokset["poistuneet"]),
        "Muuttuneita": len(tulokset["muuttuneet"]),
        "Ajettu": aikaleima(),
        "Ohjelmaversio": __version__,
    }
    tuloste = (
        Path(args.tuloste)
        if args.tuloste
        else Path(args.uusi).with_name(f"{Path(args.uusi).stem}_vertailu.xlsx")
    )
    kirjoita_vertailu(tuloste, tulokset, meta)
    print(f"\nVertailu: {tuloste}")
    return 1 if len(tulokset["uudet"]) else 0


def komento_tiivista(args, a: dict[str, Any]) -> int:
    for polku in args.raportit:
        polku = Path(polku)
        if not polku.exists():
            print(f"Tiedostoa ei löydy: {polku}", file=sys.stderr)
            return 2
        print(f"Luetaan {polku} (suuri tiedosto voi viedä muutaman minuutin) ...")
        uusi = tiivista_raportti(polku, ilmoita=lambda t: print(t, flush=True))
        koko = uusi.stat().st_size / 1e6
        print(f"  -> {uusi} ({koko:.1f} Mt)")
        for data in sorted(uusi.parent.glob(f"{uusi.stem}_data_*.csv.gz")):
            print(f"     aineisto: {data.name} ({data.stat().st_size / 1e6:.1f} Mt)")
    return 0


# --------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    # Yhteiset valitsimet kelpaavat sekä ennen alikomentoa että sen jälkeen.
    yhteiset = argparse.ArgumentParser(add_help=False)
    yhteiset.add_argument("--asetukset", default=argparse.SUPPRESS)
    yhteiset.add_argument(
        "--vaiheittain", action="store_true", default=argparse.SUPPRESS, help="näytä lokitus"
    )
    yhteiset.add_argument(
        "--tuore",
        action="store_true",
        default=argparse.SUPPRESS,
        help="ohita levyvälimuisti ja hae luvut uudelleen palvelimelta",
    )

    jasennin = argparse.ArgumentParser(
        prog="pxtarkistus", description="Verohallinnon verotilastojen ristiintarkistus"
    )
    jasennin.add_argument("--asetukset", default="asetukset.yaml")
    jasennin.add_argument("--vaiheittain", action="store_true", help="näytä lokitus")
    jasennin.add_argument(
        "--tuore",
        action="store_true",
        help="ohita levyvälimuisti ja hae luvut uudelleen palvelimelta",
    )
    jasennin.add_argument("--versio", action="version", version=f"pxtarkistus {__version__}")
    alikomennot = jasennin.add_subparsers(dest="komento", required=True)

    k = alikomennot.add_parser(
        "kartoita", parents=[yhteiset], help="käy tietokantapuu läpi ja listaa taulut"
    )
    k.add_argument("--juuri", default="", help="aloituspolku, esim. Henkiloasiakkaiden_tuloverot")
    k.add_argument("--tuloste", help="CSV-tiedosto (oletus taulut.csv)")
    k.set_defaults(func=komento_kartoita)

    m = alikomennot.add_parser(
        "muuttujat", parents=[yhteiset], help="näytä taulun muuttujat ja tunnistetut roolit"
    )
    m.add_argument("--taulu", required=True)
    m.set_defaults(func=komento_muuttujat)

    e = alikomennot.add_parser("erat", parents=[yhteiset], help="listaa taulun tilastoerät")
    e.add_argument("--taulu", required=True)
    e.add_argument("--haku", help="hakusana erän nimestä tai koodista")
    e.set_defaults(func=komento_erat)

    ti = alikomennot.add_parser(
        "tiivista", parents=[yhteiset],
        help="muunna vanha raportti kevyeksi (aineisto erillisiin .csv.gz-tiedostoihin)",
    )
    ti.add_argument("raportit", nargs="+", help="raporttitiedosto(t)")
    ti.set_defaults(func=komento_tiivista)

    v = alikomennot.add_parser(
        "vertaa", parents=[yhteiset],
        help="vertaa kahden ajon havaintoja: uudet, poistuneet ja muuttuneet",
    )
    v.add_argument("vanha", help="aiempi raportti (.xlsx)")
    v.add_argument("uusi", help="uudempi raportti (.xlsx)")
    v.add_argument("--tuloste", help="vertailutiedosto (oletus <uusi>_vertailu.xlsx)")
    v.set_defaults(func=komento_vertaa)

    t = alikomennot.add_parser(
        "tarkista", parents=[yhteiset], help="aja tarkistukset ja kirjoita raportti"
    )
    t.add_argument("--joukko", required=True, help="joukon nimi, pilkulla erotettu lista tai 'kaikki'")
    t.add_argument(
        "--verovuosi",
        help="tarkistettava vuosi, esim. 2025, tai 'uusin' = tuorein julkaistu (oletus asetuksista)",
    )
    t.add_argument(
        "--vuodet",
        help="'kaikki' vertaa näkymiä jokaiselta verovuodelta (aikasarjatarkistus hakee "
        "luvut joka tapauksessa, joten lisäkustannus on pieni)",
    )
    t.add_argument(
        "--osasummavuodet",
        help="osasummatarkistuksen vuodet: 'kaikki' tai pilkkulista (oletus: --verovuosi). "
        "Kaikki vuodet moninkertaistaa haettavan datan, joten ajo kestää tunteja.",
    )
    t.add_argument(
        "--tarkistukset", help="pilkkulista: ristiin,osasummat,aikasarja,erahierarkia,alueet "
        "(oletus asetuksista; alueet vaatii postinumerotaulut)"
    )
    t.add_argument("--tunnusluvut", help="esim. Sum,N")
    t.add_argument("--erat-tiedosto", help="tekstitiedosto, yksi erätunnus per rivi")
    t.add_argument(
        "--max-erat", type=int, help="rajaa tarkistettavat erät näin moneen (oletus: kaikki erät)"
    )
    t.add_argument("--raportti", help="raporttihakemisto")
    t.add_argument(
        "--kuittaukset",
        help="YAML-tiedosto jo selvitetyistä havainnoista (oletus kuittaukset.yaml, jos on)",
    )
    t.add_argument("--tilannevedos", help="JSON-tiedosto revisiovertailuun")
    t.add_argument(
        "--erahierarkia-saannot", help="JSON-tiedosto vahvistetuille yläerä–alaerä-suhteille"
    )
    t.set_defaults(func=komento_tarkista)

    args = jasennin.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.vaiheittain else logging.WARNING,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )
    # Tiedostoja käsittelevät komennot eivät tarvitse asetuksia; niitä voi ajaa
    # myös hakemistosta, jossa asetukset.yaml:ia ei ole.
    if args.komento in ("vertaa", "tiivista"):
        return args.func(args, {})
    asetukset = lataa_asetukset(args.asetukset)
    return args.func(args, asetukset)


if __name__ == "__main__":
    sys.exit(main())
