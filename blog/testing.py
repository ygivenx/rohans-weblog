"""Shared settings for tests that render pages without running collectstatic."""

from unittest.mock import patch

TEST_STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


class StarSourcesStub:
    """Keep pipeline tests offline: every star a project has was gained this week."""

    def setUp(self):
        super().setUp()

        def measured(repos, **kwargs):
            for repo in repos:
                if repo.stars_gained is None:
                    repo.stars_gained = repo.stars
            return len(repos)

        for name, value in (
            ("fetch_trending", lambda **kwargs: {}),
            ("fetch_repositories", lambda slugs, **kwargs: []),
            ("measure_star_gains", measured),
        ):
            patcher = patch(f"research.github_stars.{name}", side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)
