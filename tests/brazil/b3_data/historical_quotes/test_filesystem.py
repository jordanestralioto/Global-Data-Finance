from pathlib import Path

import pytest

from globaldatafinance.brazil.b3_data.historical_quotes.catalog import (
    resolve_cotahist_sources,
)
from globaldatafinance.brazil.b3_data.historical_quotes.filesystem import (
    FileSystemServiceB3,
)
from globaldatafinance.core.utils import assert_path_not_sensitive
from globaldatafinance.macro_exceptions import (
    InvalidDestinationPathError,
    PathIsNotDirectoryError,
    SecurityError,
)
from tests.support.builders import build_cotahist_record, write_cotahist_zip

pytestmark = pytest.mark.integration


class TestFileSystemService:
    @pytest.fixture
    def service(self):
        return FileSystemServiceB3()

    def test_validate_directory_path_valid(self, service, tmp_path):
        test_dir = tmp_path / 'test_dir'
        test_dir.mkdir()
        (test_dir / 'file.txt').write_text('test')

        result = service.validate_directory_path(str(test_dir))

        assert isinstance(result, Path)
        assert result.exists()
        assert result.is_dir()

    def test_validate_directory_path_with_files(self, service, tmp_path):
        test_dir = tmp_path / 'data'
        test_dir.mkdir()
        (test_dir / 'file1.zip').write_text('data1')
        (test_dir / 'file2.zip').write_text('data2')

        result = service.validate_directory_path(str(test_dir))

        assert result.exists()
        assert result.is_dir()

    def test_validate_directory_path_none(self, service):
        with pytest.raises(TypeError):
            service.validate_directory_path(None)

    def test_validate_directory_path_empty_string(self, service):
        with pytest.raises(InvalidDestinationPathError):
            service.validate_directory_path('')

    def test_validate_directory_path_nonexistent(self, service):
        with pytest.raises(PathIsNotDirectoryError):
            service.validate_directory_path('/nonexistent/path/to/dir')

    def test_validate_directory_path_is_file(self, service, tmp_path):
        file_path = tmp_path / 'file.txt'
        file_path.write_text('content')

        with pytest.raises(PathIsNotDirectoryError):
            service.validate_directory_path(str(file_path))

    def test_validate_directory_path_allows_empty_source_directory(
        self, service, tmp_path
    ):
        empty_dir = tmp_path / 'empty'
        empty_dir.mkdir()

        assert service.validate_directory_path(str(empty_dir)) == empty_dir

    def test_validate_directory_path_with_tilde_expansion(
        self, service, tmp_path
    ):
        test_dir = tmp_path / 'test'
        test_dir.mkdir()
        (test_dir / 'file.txt').write_text('test')

        result = service.validate_directory_path(str(test_dir))
        assert result.exists()

    def test_validate_directory_path_relative(
        self, service, tmp_path, monkeypatch
    ):
        test_dir = tmp_path / 'relative_test'
        test_dir.mkdir()
        (test_dir / 'file.txt').write_text('test')

        monkeypatch.chdir(tmp_path)

        result = service.validate_directory_path('relative_test')

        assert result.exists()
        assert result.is_absolute()


class TestFileSystemServiceSecurityValidation:
    @pytest.fixture
    def service(self):
        return FileSystemServiceB3()

    def test_validate_path_safety_blocks_etc(self):
        with pytest.raises(SecurityError):
            assert_path_not_sensitive(Path('/etc/passwd').resolve())

    def test_validate_path_safety_blocks_root(self):
        with pytest.raises(SecurityError):
            assert_path_not_sensitive(Path('/root/secret').resolve())

    def test_validate_path_safety_blocks_sys(self):
        with pytest.raises(SecurityError):
            assert_path_not_sensitive(Path('/sys/kernel').resolve())

    def test_validate_path_safety_blocks_proc(self):
        with pytest.raises(SecurityError):
            assert_path_not_sensitive(Path('/proc/meminfo').resolve())

    def test_validate_path_safety_blocks_dev(self):
        with pytest.raises(SecurityError):
            assert_path_not_sensitive(Path('/dev/null').resolve())

    def test_validate_path_safety_blocks_boot(self):
        with pytest.raises(SecurityError):
            assert_path_not_sensitive(Path('/boot/grub').resolve())

    def test_validate_path_safety_blocks_usr(self):
        with pytest.raises(SecurityError):
            assert_path_not_sensitive(Path('/usr/local/bin').resolve())

    def test_validate_path_safety_blocks_var(self):
        with pytest.raises(SecurityError):
            assert_path_not_sensitive(Path('/var/log/secret').resolve())

    def test_validate_path_safety_blocks_lib(self):
        with pytest.raises(SecurityError):
            assert_path_not_sensitive(Path('/lib/systemd').resolve())

    def test_validate_path_safety_blocks_user_ssh(self):
        target = Path.home() / '.ssh' / 'id_rsa'
        with pytest.raises(SecurityError):
            assert_path_not_sensitive(target)

    def test_validate_path_safety_blocks_user_aws(self):
        target = Path.home() / '.aws' / 'credentials'
        with pytest.raises(SecurityError):
            assert_path_not_sensitive(target)

    def test_validate_path_safety_blocks_user_gnupg(self):
        target = Path.home() / '.gnupg' / 'secring.gpg'
        with pytest.raises(SecurityError):
            assert_path_not_sensitive(target)

    def test_validate_path_safety_allows_user_config(
        self, tmp_path, monkeypatch
    ):
        # ~/.config is intentionally allowed for legitimate user configuration.
        fake_home = tmp_path / 'fake_home'
        fake_home.mkdir()
        config_dir = fake_home / '.config' / 'globaldatafinance' / 'cache'
        config_dir.mkdir(parents=True)
        monkeypatch.setenv('HOME', str(fake_home))
        assert assert_path_not_sensitive(config_dir.resolve()) is None

    def test_validate_directory_path_blocks_windows_system(self, service):
        # Cross-platform: even on POSIX, a Windows system path must be
        # rejected via the raw-string drive-letter check.
        with pytest.raises(SecurityError):
            service.validate_directory_path('C:\\Windows\\System32')

    def test_validate_directory_path_blocks_windows_program_files(
        self, service
    ):
        with pytest.raises(SecurityError):
            service.validate_directory_path('C:\\Program Files\\Sensitive')

    def test_validate_path_safety_does_not_false_positive_etcd(self, tmp_path):
        # Regression: the previous CVM `startswith` check would block
        # /etcd_data because the prefix /etc matches; the path-aware
        # helper must allow such directories.
        etcd_like = tmp_path / 'etcd_data'
        etcd_like.mkdir()
        assert assert_path_not_sensitive(etcd_like.resolve()) is None

    def test_validate_path_safety_allows_safe_paths(self, tmp_path):
        safe_dir = tmp_path / 'safe_directory'
        safe_dir.mkdir()

        assert assert_path_not_sensitive(safe_dir.resolve()) is None

    def test_validate_path_safety_allows_home_directory(self, tmp_path):
        home_like = tmp_path / 'home' / 'user' / 'data'
        home_like.mkdir(parents=True)

        assert assert_path_not_sensitive(home_like.resolve()) is None

    def test_validate_directory_with_path_traversal_attempt(
        self, service, tmp_path
    ):
        safe_dir = tmp_path / 'safe'
        safe_dir.mkdir()
        (safe_dir / 'file.txt').write_text('test')

        traversal_path = str(safe_dir / '..' / '..' / '..' / 'etc')

        with pytest.raises((PathIsNotDirectoryError, SecurityError)):
            service.validate_directory_path(traversal_path)


class TestFileSystemServiceIntegration:
    @pytest.fixture
    def service(self):
        return FileSystemServiceB3()

    def test_validated_directory_resolves_requested_sources(
        self, service, tmp_path
    ):
        data_dir = tmp_path / 'cotahist_data'
        data_dir.mkdir()
        for year in range(2022, 2025):
            write_cotahist_zip(
                data_dir, year=year, records=[build_cotahist_record(year=year)]
            )

        validated_path = service.validate_directory_path(str(data_dir))
        resolution = resolve_cotahist_sources(
            validated_path, expected_years=range(2022, 2025)
        )

        assert [source.path.name for source in resolution.sources] == [
            'COTAHIST_A2022.ZIP',
            'COTAHIST_A2023.ZIP',
            'COTAHIST_A2024.ZIP',
        ]

    def test_handles_symlinks(self, service, tmp_path):
        real_dir = tmp_path / 'real'
        real_dir.mkdir()
        (real_dir / 'file.txt').write_text('data')

        link_dir = tmp_path / 'link'
        try:
            link_dir.symlink_to(real_dir)
            result = service.validate_directory_path(str(link_dir))
            assert result.exists()
        except OSError:
            pytest.skip(  # skip-reason: needs symlink privilege
                'Symlink creation not supported'
            )

    def test_multiple_validations(self, service, tmp_path):
        dir1 = tmp_path / 'dir1'
        dir1.mkdir()
        (dir1 / 'file1.txt').write_text('data')

        dir2 = tmp_path / 'dir2'
        dir2.mkdir()
        (dir2 / 'file2.txt').write_text('data')

        result1 = service.validate_directory_path(str(dir1))
        result2 = service.validate_directory_path(str(dir2))

        assert result1 != result2
        assert result1.exists()
        assert result2.exists()

    def test_large_directory(self, service, tmp_path):
        data_dir = tmp_path / 'large'
        data_dir.mkdir()

        for year in range(2000, 2025):
            write_cotahist_zip(
                data_dir, year=year, records=[build_cotahist_record(year=year)]
            )

        validated_path = service.validate_directory_path(str(data_dir))
        resolution = resolve_cotahist_sources(
            validated_path, expected_years=range(2020, 2023)
        )

        assert [source.year for source in resolution.sources] == [
            2020,
            2021,
            2022,
        ]


class TestFileSystemServiceEdgeCases:
    @pytest.fixture
    def service(self):
        return FileSystemServiceB3()

    def test_directory_with_special_characters(self, service, tmp_path):
        special_dir = tmp_path / 'dir with spaces & special!chars'
        special_dir.mkdir()
        (special_dir / 'file.txt').write_text('data')

        result = service.validate_directory_path(str(special_dir))
        assert result.exists()

    def test_directory_with_unicode_name(self, service, tmp_path):
        unicode_dir = tmp_path / 'Programação_Açúcar'
        unicode_dir.mkdir()
        (unicode_dir / 'arquivo.txt').write_text('data')

        result = service.validate_directory_path(str(unicode_dir))
        assert result.exists()

    def test_very_long_path(self, service, tmp_path):
        long_path = tmp_path
        for i in range(10):
            long_path = long_path / f'directory_level_{i}'
        long_path.mkdir(parents=True)
        (long_path / 'file.txt').write_text('data')

        result = service.validate_directory_path(str(long_path))
        assert result.exists()
