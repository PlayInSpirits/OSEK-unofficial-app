"""Select the update channel and worker for the running operating system."""

import os

if os.name == 'nt':
    from .platforms.windows_updates import (
        check_release,
        confirm_update_started,
        download_release,
        install_release,
        update_error,
        verified_cached,
    )
else:
    from .platforms.linux_updates import (
        check_release,
        confirm_update_started,
        download_release,
        install_release,
        update_error,
        verified_cached,
    )

__all__ = ['check_release', 'confirm_update_started', 'download_release', 'install_release', 'update_error', 'verified_cached']
