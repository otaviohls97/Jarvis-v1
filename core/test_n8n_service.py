import json
import os
import subprocess
import unittest
from unittest.mock import patch

from core import n8n_service as service


def container(running=True):
    return [{
        "Config": {"Image": service.IMAGE, "Labels": {service.LABEL: "n8n"}},
        "HostConfig": {"PortBindings": {
            "5678/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5678"}],
        }},
        "Mounts": [{"Type": "volume", "Name": service.VOLUME,
                    "Destination": "/home/node/.n8n"}],
        "State": {"Running": running},
    }]


class N8nServiceTests(unittest.TestCase):
    def test_setup_installs_owned_container_with_loopback_and_persistent_volume(self):
        calls = []

        def docker(*args, **kwargs):
            calls.append(args)
            return ""

        with patch.object(service, "_docker", side_effect=docker), \
             patch.object(service, "_healthy", return_value=True):
            self.assertIn("responding", service.start(install=True))
        self.assertIn(("pull", service.IMAGE), calls)
        self.assertIn(("volume", "create", "--label",
                       f"{service.LABEL}=n8n", service.VOLUME), calls)
        run = next(call for call in calls if call[0] == "run")
        self.assertIn("127.0.0.1:5678:5678", run)
        self.assertIn(f"{service.VOLUME}:/home/node/.n8n", run)
        self.assertIn("N8N_DIAGNOSTICS_ENABLED=false", run)

    def test_regular_start_does_not_install_missing_service(self):
        with patch.object(service, "_docker", return_value="") as docker:
            self.assertEqual(service.start(), "not installed by JARVIS")
        self.assertFalse(any(c.args[0] in ("pull", "run") for c in docker.call_args_list))

    def test_existing_owned_container_is_started_and_health_checked(self):
        def docker(*args, **kwargs):
            if args[:2] == ("container", "ls"):
                return service.CONTAINER
            if args[:2] == ("container", "inspect"):
                return json.dumps(container(running=False))
            return ""

        with patch.object(service, "_docker", side_effect=docker) as call, \
             patch.object(service, "_healthy", return_value=True):
            self.assertIn("responding", service.start())
            call.assert_any_call("start", service.CONTAINER, timeout=120)

    def test_rejects_foreign_or_public_container_and_foreign_volume(self):
        data = container()
        data[0]["HostConfig"]["PortBindings"]["5678/tcp"][0]["HostIp"] = "0.0.0.0"
        with patch.object(service, "_existing", return_value=True), \
             patch.object(service, "_docker", return_value=json.dumps(data)), \
             self.assertRaises(service.ServiceError):
            service._container()
        with patch.object(service, "_existing", return_value=True), \
             patch.object(service, "_docker", return_value='[{"Labels":{}}]'), \
             self.assertRaises(service.ServiceError):
            service._ensure_volume()

    def test_does_not_report_success_without_readiness(self):
        with patch.object(service, "_daemon"), \
             patch.object(service, "_container", return_value=container()[0]), \
             patch.object(service, "_healthy", return_value=False), \
             self.assertRaisesRegex(service.ServiceError, "did not become ready"):
            service.start(wait_seconds=0)

    def test_missing_docker_is_reported(self):
        with patch.object(service.subprocess, "run", side_effect=FileNotFoundError), \
             self.assertRaisesRegex(service.ServiceError, "Docker Desktop"):
            service.start(install=True)
        with patch.object(service.subprocess, "run",
                          side_effect=subprocess.TimeoutExpired("docker", 15)):
            self.assertIn("unavailable", service.status())

    def test_windows_uses_local_docker_desktop_not_remote_context(self):
        response = subprocess.CompletedProcess(args=[], returncode=0, stdout="ok", stderr="")
        with patch.object(service.platform, "system", return_value="Windows"), \
             patch.dict(os.environ, {"DOCKER_CONTEXT": "remote", "DOCKER_HOST": "tcp://remote:2375"}), \
             patch.object(service.subprocess, "run", return_value=response) as run:
            service._docker("info")
        self.assertEqual(run.call_args.args[0][:4], [
            "docker", "--host", "npipe:////./pipe/dockerDesktopLinuxEngine", "info"])
        self.assertNotIn("DOCKER_CONTEXT", run.call_args.kwargs["env"])
        self.assertNotIn("DOCKER_HOST", run.call_args.kwargs["env"])


if __name__ == "__main__":
    unittest.main()
