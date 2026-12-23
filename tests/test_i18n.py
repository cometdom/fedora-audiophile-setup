"""French catalog checks — no root, no network.   python3 -I tests/test_i18n.py"""
import glob, re, subprocess, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
Q = r'"(?:[^"\\]|\\.)*"'
CALL = re.compile(r'(?P<fn>log_info|log_warn|log_error|log_step|ask_yes_no|resolve_input\s+[A-Z0-9_]+)\s+(?P<s>' + Q + r'(?:\s*\\\n\s*' + Q + r')*)', re.S)


def normalise(s):
    s = " ".join(p[1:-1] for p in re.findall(Q, s))
    s = s.replace('\\"', '"').replace('\\$', '$').replace('\\`', '`').replace('\\\\', '\\')
    n = [0]

    def rep(_):
        n[0] += 1
        return "{%d}" % n[0]
    s = re.sub(r'\$\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)', rep, s)
    s = re.sub(r'\$\{(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*\}', rep, s)
    return re.sub(r'\$[A-Za-z_][A-Za-z0-9_]*|\$[*@?#0-9]', rep, s)


def catalog():
    pairs = {}
    for line in (ROOT / "lib/i18n/fr.txt").read_text().splitlines():
        if "|||" in line and not line.startswith("#"):
            en, fr = (x.strip() for x in line.split("|||", 1))
            pairs[en] = fr
    return pairs


class Catalog(unittest.TestCase):
    def test_placeholders_match(self):
        for en, fr in catalog().items():
            self.assertEqual(sorted(re.findall(r"\{\d\}", en)), sorted(re.findall(r"\{\d\}", fr)), en)

    def test_every_wizard_message_has_a_french_entry(self):
        cat, missing, total = catalog(), [], 0
        for f in ["setup.sh", "lib/common.sh", "lib/web-ui.sh"] + sorted(glob.glob(str(ROOT / "modules/*.sh"))):
            text = (ROOT / f).read_text()
            for m in CALL.finditer(text):
                key = normalise(m.group("s")).strip()
                if not re.search(r"[A-Za-z]{3}", re.sub(r"\{\d\}", "", key)) or key == "{1}" or "$(" in key:
                    continue
                total += 1
                if key not in cat:
                    missing.append(key)
        self.assertGreater(total, 400)
        # messages built from nested quoting that no static catalog can match are the only tolerated gaps
        self.assertLessEqual(len(missing), 6, missing)


class Runtime(unittest.TestCase):
    def tx(self, lang, msg):
        script = f'SCRIPT_DIR={ROOT}; source {ROOT}/lib/i18n.sh; i18n_init {lang}; _tx "$1"; printf %s "$_TX"'
        return subprocess.run(["bash", "-c", script, "_", msg], capture_output=True, text=True).stdout

    def test_exact_dynamic_and_untranslated(self):
        self.assertEqual(self.tx("fr", "Bye."), "Au revoir.")
        self.assertEqual(self.tx("fr", "Installing kernel-rt"), "Installation de kernel-rt")
        self.assertEqual(self.tx("fr", "  Failed to remove /x."), "  Échec de la suppression de /x.")
        self.assertEqual(self.tx("fr", "Choose [1]: "), "Choix [1] : ")
        self.assertEqual(self.tx("fr", "Something nobody translated"), "Something nobody translated")
        self.assertEqual(self.tx("en", "Bye."), "Bye.")
        self.assertEqual(self.tx("de", "Bye."), "Bye.")                # unknown language falls back to English

    def test_special_characters_do_not_break_matching(self):
        self.assertEqual(self.tx("fr", "DRY-RUN: would write /etc/a.b (MACAddress=aa, Name=eth-diretta, MTUBytes=9000)"),
                         "SIMULATION : écrirait /etc/a.b (MACAddress=aa, Name=eth-diretta, MTUBytes=9000)")
        self.assertEqual(self.tx("fr", "Removing legacy NM profile 'diretta-x[1]' (UUID a.b) — replaced by 'p*' bound to the stable name."),
                         "Suppression de l'ancien profil NM 'diretta-x[1]' (UUID a.b) — remplacé par 'p*' lié au nom stable.")


if __name__ == "__main__":
    unittest.main()
