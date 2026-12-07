import fnmatch
import json
import os
from pathlib import Path, PurePosixPath
import unittest
from unittest.mock import AsyncMock, patch
from config import _normalize_mongo_url
from helpers import updater

ROOT = Path(__file__).resolve().parents[1]


def _dockerignore_excludes(rel_path: str, lines: list[str]) -> bool:
    """Evaluate BuildKit/Docker .dockerignore rules for a root-relative POSIX path."""
    path = PurePosixPath(rel_path)
    ignored = False
    for raw in lines:
        rule = raw.strip()
        if not rule or rule.startswith('#'):
            continue
        negate = rule.startswith('!')
        if negate:
            rule = rule[1:].strip()
        rule = rule.strip('/')
        if not rule:
            continue
        matched = False
        if rule == '**':
            matched = True
        elif rule.endswith('/**'):
            prefix = rule[:-3]
            matched = str(path).startswith(prefix + '/')
        elif '/' not in rule:
            matched = fnmatch.fnmatch(str(path), rule) or any(fnmatch.fnmatch(p, rule) for p in path.parts)
        else:
            matched = fnmatch.fnmatch(str(path), rule) or str(path).startswith(rule + '/')
        if matched:
            ignored = not negate
    return ignored


class DockerContextAndRailwayConfigTests(unittest.TestCase):
    def test_every_dockerfile_copy_source_exists_and_is_not_dockerignored(self):
        dockerfile = (ROOT / 'Dockerfile').read_text(encoding='utf-8')
        dockerignore = (ROOT / '.dockerignore').read_text(encoding='utf-8').splitlines()
        copied_sources = []
        for line in dockerfile.splitlines():
            stripped = line.strip()
            if not stripped.upper().startswith('COPY ') or '--from=' in stripped:
                continue
            tokens = stripped.split()[1:]
            sources = tokens[:-1]
            copied_sources.extend(sources)

        self.assertTrue(copied_sources, 'Expected COPY instructions in Dockerfile')
        for src in copied_sources:
            clean = src.rstrip('/')
            target = ROOT / clean
            self.assertTrue(target.exists(), f'Dockerfile COPY source missing from repo: {src}')
            if target.is_file():
                self.assertFalse(
                    _dockerignore_excludes(clean, dockerignore),
                    f'Dockerfile COPY file "{src}" is excluded by .dockerignore!',
                )
            elif target.is_dir():
                files = [p.relative_to(ROOT).as_posix() for p in target.rglob('*') if p.is_file() and '__pycache__' not in p.parts]
                self.assertTrue(files, f'Dockerfile COPY directory "{src}" has no files')
                included = [f for f in files if not _dockerignore_excludes(f, dockerignore)]
                self.assertTrue(included, f'All files in Dockerfile COPY directory "{src}" are excluded by .dockerignore!')

    def test_railway_json_points_to_existing_dockerfile_with_typed_deploy_fields(self):
        cfg = json.loads((ROOT / 'railway.json').read_text(encoding='utf-8'))
        self.assertEqual(cfg['build']['builder'], 'DOCKERFILE')
        self.assertTrue((ROOT / cfg['build']['dockerfilePath']).is_file())
        deploy = cfg['deploy']
        self.assertIsInstance(deploy['overlapSeconds'], int)
        self.assertEqual(deploy['overlapSeconds'], 0)
        self.assertIsInstance(deploy['drainingSeconds'], int)
        self.assertEqual(deploy['numReplicas'], 1)
        self.assertFalse(deploy['sleepApplication'])

    def test_single_shared_mtproto_userbot_prevents_duplicate_session_races(self):
        import asyncio
        from core.clients import assistant, voice
        asyncio.get_event_loop().run_until_complete(asyncio.sleep(0))
        self.assertIs(assistant._client, voice.userbot)
        self.assertFalse(voice.userbot.no_updates)
        self.assertTrue(voice.userbot.in_memory)

    def test_mongo_url_angle_brackets_and_special_chars_normalized(self):
        self.assertEqual(
            _normalize_mongo_url('mongodb+srv://wpmandi:<kankan28>@cluster0.eiuktwp.mongodb.net/'),
            'mongodb+srv://wpmandi:kankan28@cluster0.eiuktwp.mongodb.net/',
        )
        self.assertEqual(
            _normalize_mongo_url('mongodb+srv://user:p@ss#1@cluster0.example.mongodb.net/?retryWrites=true'),
            'mongodb+srv://user:p%40ss%231@cluster0.example.mongodb.net/?retryWrites=true',
        )


class ManagedDeploymentTests(unittest.IsolatedAsyncioTestCase):
    async def test_managed_update_cannot_clone_or_install(self):
        for environment in ({'RAILWAY_PROJECT_ID': 'project'}, {'SANA_MANAGED_DEPLOYMENT': '1'}, {'ALICE_MANAGED_DEPLOYMENT': '1'}):
            with self.subTest(environment=environment), patch.dict(os.environ, environment, clear=True), patch.object(updater, 'run', new_callable=AsyncMock) as run:
                with self.assertRaisesRegex(updater.UpdateError, 'redeploy'):
                    await updater.check_update()
                with self.assertRaisesRegex(updater.UpdateError, 'redeploy'):
                    await updater.install_update(None)
                run.assert_not_awaited()

    def test_vps_keeps_existing_updater(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(updater.managed_deployment())

    async def test_default_custom_build_does_not_pull_upstream(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(updater, 'run', new_callable=AsyncMock) as run:
            with self.assertRaisesRegex(updater.UpdateError, 'SANA X MUSIC custom build'):
                await updater.check_update()
            run.assert_not_awaited()
