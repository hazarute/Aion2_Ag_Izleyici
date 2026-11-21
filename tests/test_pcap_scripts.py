"""Paket kaydı kurma/kaldırma betikleri: metin olarak ve `bash -n` ile denetlenir, ÇALIŞTIRILMAZ
(betikler root ister, systemd'ye ve /etc'ye yazar)."""
import re
import subprocess
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
INSTALL = PROJECT_ROOT / "scripts" / "paket-kaydi-kur.sh"
UNINSTALL = PROJECT_ROOT / "scripts" / "paket-kaydi-kaldir.sh"

EXECSTART = ('ExecStart=/usr/bin/tcpdump -i any -n -p -s 96 -U -Z ${KULLANICI} -C 10 -W 20 '
             '-w ${RING_DIR}/kayit.pcap "tcp port 13328 or (udp and not port 53 and not port 443 '
             'and not port 123 and not port 5353 and not port 2408)"')
UNIT_LINES = (
    "[Unit]",
    "Description=Aion 2 Ağ İzleyici paket başlığı kaydı (yalnız başlık, bellekte dönen 20x10 MB)",
    "After=network-online.target",
    "StartLimitIntervalSec=300",   # sürekli çöken servis sonsuz yeniden başlatma döngüsü yapmasın
    "StartLimitBurst=5",
    "[Service]",
    "ExecStartPre=+/usr/bin/install -d -o ${KULLANICI} -g ${GRUP} -m 0700 ${RING_DIR}",
    EXECSTART,
    "Restart=on-failure",
    "RestartSec=10",
    "ProtectSystem=strict",
    "ReadWritePaths=-${RING_DIR}",
    "PrivateTmp=yes",
    "[Install]",
    "WantedBy=multi-user.target",
)


def text_of(path):
    return path.read_text(encoding="utf-8")


class ScriptsExistTest(unittest.TestCase):
    def test_scripts_exist_with_bash_shebang_and_strict_mode(self):
        for path in (INSTALL, UNINSTALL):
            self.assertTrue(path.is_file(), path)
            text = text_of(path)
            self.assertTrue(text.startswith("#!/usr/bin/env bash\n"), path)
            self.assertIn("set -euo pipefail", text)

    def test_bash_syntax_is_valid(self):
        for path in (INSTALL, UNINSTALL):
            result = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True,
                                    timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)


class InstallScriptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = text_of(INSTALL)

    def test_install_script_refuses_without_root_and_when_game_running(self):
        text = self.text
        self.assertIn('"$(id -u)" -ne 0', text)
        self.assertIn("sudo bash scripts/paket-kaydi-kur.sh", text)
        self.assertIn('SUDO_USER', text)
        self.assertRegex(text, r'\[ -z "\$\{SUDO_USER:-\}" \]')
        self.assertIn("ps -eo args | grep -c '[W]in64/AION2.exe'", text)
        self.assertIn("Oyun açıkken kurulum yapılmaz", text)
        # oyun denetimi, sistemde herhangi bir değişiklikten ÖNCE yapılır
        self.assertLess(text.index("Oyun açıkken kurulum yapılmaz"),
                        text.index("cat > "))
        self.assertLess(text.index("Oyun açıkken kurulum yapılmaz"),
                        text.index("systemctl daemon-reload"))

    def test_requires_existing_tcpdump_and_never_installs_it(self):
        self.assertIn("/usr/bin/tcpdump", self.text)
        self.assertRegex(self.text, r"\[ ! -x /usr/bin/tcpdump \]")
        for forbidden in ("pacman", "apt ", "apt-get", "dnf", "zypper"):
            self.assertNotIn(forbidden, self.text)

    def test_unit_has_exact_execstart_and_no_setcap(self):
        text = self.text
        self.assertIn(EXECSTART, text)
        self.assertNotIn("setcap", text)
        self.assertIn("/etc/systemd/system/aion2-paket-kaydi.service", text)
        for line in UNIT_LINES:
            self.assertIn("\n" + line + "\n", text, line)
        # birim satırları brief'teki sırayla durur
        positions = [text.index("\n" + line + "\n") for line in UNIT_LINES]
        self.assertEqual(positions, sorted(positions))

    def test_ring_lives_in_ram_and_matches_the_app_path(self):
        from aion2_ag_izleyici import paths
        text = self.text
        self.assertIn(f'RING_DIR="{paths.PCAP_RING_DIR}"', text)
        self.assertEqual(str(paths.PCAP_RING_DIR), "/run/aion2-paket-kaydi")
        self.assertNotIn("XDG_STATE_HOME", text)
        # systemd'nin RuntimeDirectory'si klasörü her başlatmada root'a geri verir: kullanılmaz
        self.assertNotRegex(text, r"(?m)^RuntimeDirectory")
        self.assertIn('GRUP="$(id -gn "$KULLANICI")"', text)
        # başarı denetimi kullanıcının gözünden yapılır (okuyamıyorsa "çalışıyor" denmez)
        self.assertIn('runuser -u "$KULLANICI" -- find "$RING_DIR"', text)
        self.assertIn("SSD'ye yazılmaz", text)

    def test_old_ssd_ring_is_removed_as_the_user_without_following_symlinks(self):
        text = self.text
        self.assertIn('OLD_RING_DIR="$HOME_DIR/.local/state/aion2-ag-izleyici/pcap/ring"', text)
        self.assertIn('[ ! -L "$OLD_RING_DIR" ]', text)
        self.assertIn('runuser -u "$KULLANICI" -- rm -rf -- "$OLD_RING_DIR"', text)
        self.assertNotRegex(text, r"(?m)^\s*rm -rf")
        # eski klasör, servis yeni yere geçtikten SONRA silinir
        self.assertLess(text.index("systemctl enable --now"), text.index('rm -rf -- "$OLD_RING_DIR"'))

    def test_enables_service_and_reports_success(self):
        text = self.text
        self.assertIn("systemctl daemon-reload", text)
        self.assertIn("systemctl enable --now aion2-paket-kaydi.service", text)
        self.assertIn("sleep 5", text)
        self.assertIn("systemctl is-active --quiet aion2-paket-kaydi.service", text)
        self.assertIn("Paket kaydı kuruldu ve çalışıyor.", text)

    def test_scripts_do_not_touch_network_config(self):
        for path in (INSTALL, UNINSTALL):
            text = text_of(path)
            for forbidden in ("warp-cli", "ip route", "resolvectl", "nft", "iptables",
                              "setcap", "tcpdump -i any -n -p -s 96 -w /tmp"):
                self.assertNotIn(forbidden, text, f"{path.name}: {forbidden}")
            # yalnız kendi birim dosyasına yazar
            self.assertEqual(set(re.findall(r"/etc/[\w./-]+", text)),
                             {"/etc/systemd/system/aion2-paket-kaydi.service"}, path.name)


class UninstallScriptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = text_of(UNINSTALL)

    def test_uninstall_removes_unit_and_ring_keeps_saved(self):
        text = self.text
        self.assertIn('"$(id -u)" -ne 0', text)
        self.assertIn("systemctl disable --now aion2-paket-kaydi.service", text)
        self.assertIn("rm -f /etc/systemd/system/aion2-paket-kaydi.service", text)
        self.assertIn("systemctl daemon-reload", text)
        self.assertIn('rm -rf -- "$RING_DIR"', text)
        # yalnız ring klasörü silinir; saklanan anlık görüntüler korunur ve bu söylenir
        self.assertNotRegex(text, r"rm -rf[^\n]*saved")
        self.assertNotRegex(text, r"(?m)rm -rf[^\n]*pcap\"?\s*$")
        self.assertIn("saved", text)
        self.assertIn("korunur", text)
        # silinecek yol ring klasörü gibi görünmüyorsa hiçbir şey silinmez
        self.assertIn("/*/aion2-ag-izleyici/pcap/ring)", text)

    def test_uninstall_deletes_as_owner_and_refuses_symlinks_and_root_owned(self):
        text = self.text
        self.assertIn('[ -L "$RING_DIR" ]', text)
        self.assertIn('[ -L "$CURRENT" ]', text)
        self.assertIn('stat -c %U -- "$RING_DIR"', text)
        self.assertIn('[ "$OWNER" = "root" ]', text)
        self.assertIn('runuser -u "$OWNER" -- rm -rf -- "$RING_DIR"', text)
        # root olarak doğrudan rm -rf yalnız root'a ait /run altındaki kendi klasörü için
        self.assertEqual(re.findall(r"(?m)^\s*rm -rf.*$", text),
                         ["  rm -rf -- /run/aion2-paket-kaydi"])
        self.assertIn("[ ! -L /run/aion2-paket-kaydi ]", text)
        # bellekteki kayıt, servis durdurulduktan SONRA silinir
        self.assertLess(text.index("systemctl disable --now"),
                        text.index("rm -rf -- /run/aion2-paket-kaydi"))
        self.assertIn("sembolik bağ", text)

    def test_unit_is_removed_before_daemon_reload_and_ring_last(self):
        text = self.text
        self.assertLess(text.index("systemctl disable --now"), text.index("rm -f /etc/systemd"))
        self.assertLess(text.index("rm -f /etc/systemd"), text.index("systemctl daemon-reload"))
        self.assertLess(text.index("systemctl daemon-reload"), text.index('rm -rf -- "$RING_DIR"'))


class ReadmeSectionTest(unittest.TestCase):
    def test_readme_documents_install_remove_and_limits(self):
        text = text_of(PROJECT_ROOT / "README.tr.md")
        start = text.index("## Paket kaydı (isteğe bağlı)")
        section = text[start:text.index("\n## ", start + 1)]
        for phrase in ("sudo bash scripts/paket-kaydi-kur.sh", "sudo bash scripts/paket-kaydi-kaldir.sh",
                       "paketlerin **başlıklarını**", "port 13328", "200 MB", "300 MB",
                       "**7 gün**", "1 GB", "**silinmez**", "oyun açıkken kurulum yapılmaz",
                       "Paket kaydı kuruldu ve çalışıyor."):
            self.assertIn(phrase, section)
        for path in ("scripts/paket-kaydi-kur.sh", "scripts/paket-kaydi-kaldir.sh"):
            self.assertTrue((PROJECT_ROOT / path).is_file(), path)

    def test_readme_safety_section_mentions_trace_targets_and_listen_only(self):
        text = text_of(PROJECT_ROOT / "README.tr.md")
        start = text.index("## Uygulama neye dokunmaz")
        section = text[start:text.index("\n## ", start + 1)]
        for phrase in ("mirror.fra10.de.leaseweb.net", "www.ulakbim.gov.tr", "ICMP",
                       "hiçbir zaman oyun sunucularına gönderilmez", "yalnızca dinler"):
            self.assertIn(phrase, section)


if __name__ == "__main__":
    unittest.main()
