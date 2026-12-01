"""German federal state of a job, read from the city and location text the sources give (no geocoding).
A posting naming several cities counts for each of their states. Unlisted towns, "Germany" alone and
places abroad fall under "other"."""
# key -> (label, state code, state names, cities)
_STATES = {
    "nw": ("North Rhine-Westphalia (NRW)", "nw", "nordrhein[- ]westfalen|north rhine[- ]westphalia|nrw",
           "köln|cologne|düsseldorf|duesseldorf|dortmund|essen|bonn|aachen|münster|bielefeld|bochum|wuppertal|duisburg|"
           "paderborn|gelsenkirchen|mönchengladbach|krefeld|oberhausen|hagen|hamm|leverkusen|siegen|gütersloh|"
           "paderborn|detmold|lemgo|lippstadt|soest|unna|herne|herten|mülheim|solingen|remscheid|neuss|ratingen|"
           "meerbusch|bergisch gladbach|gummersbach|sankt augustin|siegburg|troisdorf|jülich|düren|würselen|"
           "herzogenrath|harsewinkel|sassenberg|ostbevern|ibbenbüren|rheine|warstein|iserlohn|arnsberg|minden|"
           "herford|recklinghausen|marl|moers|kleve|euskirchen|hürth|frechen|kerpen|pulheim|brühl"),
    "by": ("Bavaria", "by", "bayern|bavaria",
           "münchen|m%c3%bcnchen|munich|nürnberg|nuremberg|augsburg|regensburg|erlangen|fürth|ingolstadt|würzburg|"
           "bamberg|bayreuth|passau|landshut|rosenheim|kempten|neu-ulm|aschaffenburg|coburg|hof|ansbach|deggendorf|"
           "freising|garching|ottobrunn|taufkirchen|unterschleißheim|oberpfaffenhofen|weßling|gilching|gauting|"
           "pullach|penzberg|parsdorf|vaterstetten|aschheim|dingolfing|neutraubling|neuburg|altdorf|aresing|"
           "elchingen|grafenau|gunzenhausen|kemnath|kitzingen|lohr am main|mömbris|möhrendorf|nördlingen|raubling|"
           "rehau|rödental|röthenbach|sailauf|waldkraiburg|waltenhofen|herzogenaurach|schweinfurt|straubing|amberg"),
    "bw": ("Baden-Württemberg", "bw", "baden[- ]württemberg|baden-wuerttemberg",
           "stuttgart|karlsruhe|mannheim|freiburg|heidelberg|(?<ulm>)ulm|heilbronn|pforzheim|reutlingen|tübingen|"
           "sindelfingen|böblingen|(?<walldorf>)walldorf|ludwigsburg|esslingen|renningen|abstatt|affalterbach|backnang|"
           "biberach|bietigheim|ditzingen|ehningen|ellwangen|filderstadt|friedrichshafen|gottmadingen|heidenheim|"
           "kirchentellinsfurt|kusterdingen|künzelsau|leinfelden|mettingen|mönsheim|osterburken|ravensburg|riederich|"
           "rosenfeld|rot an der rot|leon-rot|schwieberdingen|schwäbisch|stutensee|tettnang|untermunkheim|waiblingen|"
           "waldkirch|wernau|winnenden|rheinmünster|aalen|konstanz|offenburg|göppingen|weinheim|bruchsal|rastatt|"
           "baden-baden|gerlingen|feuerbach|vaihingen|holzgerlingen|herrenberg|neckarsulm|oberkochen"),
    "be": ("Berlin", "be", "", "berlin(?! startup)"),
    "bb": ("Brandenburg", "bb", "brandenburg", "potsdam|cottbus|schönefeld|grünheide|zeuthen|wildau"),
    "hb": ("Bremen", "hb", "", "bremen|bremerhaven"),
    "hh": ("Hamburg", "hh", "", "hamburg"),
    "he": ("Hesse", "he", "hessen|hesse",
           "frankfurt(?! \\(oder)|wiesbaden|darmstadt|kassel|offenbach|marburg|gießen|giessen|fulda|hanau|eschborn|"
           "bad homburg|rosbach|hattersheim|lollar|melsungen|mörfelden|roßdorf|rossdorf|sulzbach \\(taunus|wetzlar"),
    "mv": ("Mecklenburg-Vorpommern", "mv", "mecklenburg[- ]vorpommern|mecklenburg-western pomerania",
           "rostock|schwerin|greifswald|stralsund|neubrandenburg|wismar|bützow"),
    "ni": ("Lower Saxony", "ni", "niedersachsen|lower saxony",
           "hannover|hanover|braunschweig|brunswick|wolfsburg|göttingen|osnabrück|oldenburg|hildesheim|lüneburg|"
           "salzgitter|aurich|bramsche|damme|duderstadt|einbeck|hasbergen|herzlake|langenhagen|stade|emden|"
           "wilhelmshaven|celle|lingen|garbsen|clausthal"),
    "rp": ("Rhineland-Palatinate", "rp", "rheinland[- ]pfalz|rhineland[- ]palatinate",
           "mainz|ludwigshafen|koblenz|trier|kaiserslautern|bingen|prüm|speyer|worms"),
    "sl": ("Saarland", "sl", "saarland", "saarbrücken|mettlach|homburg(?!er)(?<homburg>)|st\\. ingbert|saarlouis"),
    "sn": ("Saxony", "sn", "", "dresden|leipzig|chemnitz|freiberg|schkeuditz|zwickau|görlitz"),
    "st": ("Saxony-Anhalt", "st", "sachsen-anhalt|saxony-anhalt", "magdeburg|halle|dessau|weißenfels|gatersleben|wernigerode"),
    "sh": ("Schleswig-Holstein", "sh", "schleswig[- ]holstein", "kiel|lübeck|flensburg|ahrensburg|norderstedt|elmshorn|itzehoe"),
    "th": ("Thuringia", "th", "thüringen|thuringia", "jena|erfurt|weimar|ilmenau|gera|gotha|eisenach|nordhausen"),
}
LABELS = {key: label for key, (label, *_) in _STATES.items()} | {"other": "Not stated / abroad"}
# the city and location of a job as one lower-case string
TEXT = "lower(coalesce(j.city, '') || ' | ' || coalesce(j.location, ''))"
# names that also end another town's name: not after a hyphen or letter (Neu-Ulm, Mörfelden-Walldorf, Bad Homburg)
_GUARDED = {"(?<ulm>)ulm": r"(^|[^-a-zäöüß])ulm", "(?<walldorf>)walldorf": r"(^|[^-a-zäöüß])walldorf",
            "homburg(?!er)(?<homburg>)": r"(^|\| |, )homburg"}


def _pattern(code: str, names: str, cities: str) -> str:
    for placeholder, regex in _GUARDED.items():
        cities = cities.replace(placeholder, f"§{list(_GUARDED).index(placeholder)}§")
    words = "|".join(x for x in (names, cities) if x)
    plain = [w for w in words.split("|") if not w.startswith("§")]
    parts = [rf"\m({'|'.join(plain)})\M", rf", {code}, (de|germany)"]
    parts += [regex for i, regex in enumerate(_GUARDED.values()) if f"§{i}§" in words]
    if code == "bb":  # ends in a bracket, so the word boundaries above don't fit
        parts.append(r"\mfrankfurt \(oder\)")
    # "Saxony" and "Sachsen" are also part of other states' names, so only as a whole entry
    if code == "sn":
        parts.append(r"(\| |, )(saxony|sachsen)(,|$| )")
    return "|".join(parts)


PATTERNS = {key: _pattern(code, names, cities) for key, (_, code, names, cities) in _STATES.items()}


def condition(region: str) -> tuple[str, list[str]]:
    """SQL condition and parameters selecting the jobs of one region."""
    if region == "other":
        return f"{TEXT} !~ %s", ["|".join(PATTERNS.values())]
    return f"{TEXT} ~ %s", [PATTERNS[region]]
