import os
import unittest
from unittest.mock import patch, Mock
import host_helper as h

class SafetyTests(unittest.TestCase):
    def test_unknown_command(self):
        with self.assertRaises(ValueError):
            h.dispatch("run_command", {"command":"rm -rf /"})
    def test_unexpected_argument(self):
        with self.assertRaises(ValueError):
            h.dispatch("smart_health", {"device":"/dev/sda", "args":"--smart=off"})
    def test_bad_path(self):
        for path in ("/etc/shadow", "/dev/sda;rm", "/dev/../etc/shadow", "-s"):
            with self.assertRaises(ValueError):
                h.device_info(path)
    def test_confirmation_required(self):
        with patch.object(h,"filesystem_target") as target:
            for confirm in (False,"true",1):
                with self.assertRaises(ValueError):
                    h.start_filesystem_job("/dev/sda2","uuid",repair=True,confirm=confirm)
            target.assert_not_called()
    def test_mounted_partition(self):
        with patch.object(h,"device_info",return_value={"device":"/dev/sda2","major_minor":"8:2"}), patch.object(h,"mounts",return_value=[{"major_minor":"8:2","mountpoint":"/boot"}]), patch.object(h.os,"open") as opener:
            with self.assertRaises(ValueError):
                h.filesystem_target("/dev/sda2")
            opener.assert_not_called()
    def test_busy_partition(self):
        with patch.object(h,"device_info",return_value={"device":"/dev/sda2","major_minor":"8:2"}), patch.object(h,"mounts",return_value=[]), patch.object(h.os,"open",side_effect=OSError(16,"busy")), patch.object(h,"run") as runner:
            with self.assertRaises(ValueError):
                h.filesystem_target("/dev/sda2")
            runner.assert_not_called()
    def test_uuid_mismatch(self):
        with patch.object(h,"filesystem_target",return_value={"uuid":"not-matching"}), patch.object(h.subprocess,"Popen") as popen:
            with self.assertRaises(ValueError):
                h.start_filesystem_job("/dev/sda2","old-uuid",True,True)
            popen.assert_not_called()
    def test_fsck_codes(self):
        self.assertEqual(h.fsck_exit(5),["errors corrected","errors remain"])
    def test_apt_confirmation(self):
        with patch.object(h,"package_cleanup_plan") as plan:
            with self.assertRaises(ValueError):
                h.apply_package_cleanup("abc",False)
            plan.assert_not_called()
    def test_apt_plan_changed(self):
        with patch.object(h,"package_cleanup_plan",return_value={"plan_id":"new"}), patch.object(h.subprocess,"Popen") as popen:
            with self.assertRaises(ValueError):
                h.apply_package_cleanup("old",True)
            popen.assert_not_called()
    def test_apt_blocked(self):
        with patch.object(h,"package_cleanup_plan",return_value={"plan_id":"same","blocked_reasons":["kernel"]}), patch.object(h.subprocess,"Popen") as popen:
            with self.assertRaises(ValueError):
                h.apply_package_cleanup("same",True)
            popen.assert_not_called()
    def test_apt_running_kernel_protected(self):
        release=os.uname().release
        with patch.object(h,"run",return_value={"exit_code":0,"stdout":f"Purg linux-image-{release} [1]\n","stderr":""}), patch.object(h,"installed_kernel_images",return_value=[f"linux-image-{release}","linux-image-6.1.0-old"]):
            self.assertTrue(h.package_cleanup_plan()["blocked_reasons"])

if __name__=="__main__":
    unittest.main()
