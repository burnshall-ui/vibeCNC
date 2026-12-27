import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Tuple


@dataclass(frozen=True)
class CamoticsPreview:
    text: str
    notice: str = ""


class CamoticsBridge:
    def __init__(self, cfg):
        self.cfg = cfg.data
        self.process = None
        # Fixed temp file for hot-reload
        self.tmp_file = os.path.join(tempfile.gettempdir(), "vibe_cnc_live.nc")

    def _validate_exe_path(self, exe_path: str) -> Tuple[bool, str]:
        """Validates if CAMotics executable path is valid"""
        if not exe_path:
            return (False, "config.yaml: paths.camotics_exe is empty")
        
        # Check if absolute path exists
        if os.path.isabs(exe_path):
            if not os.path.exists(exe_path):
                return (False, f"CAMotics EXE not found: {exe_path}\nPlease check config.yaml → paths.camotics_exe")
            if not os.access(exe_path, os.X_OK):
                return (False, f"CAMotics EXE is not executable: {exe_path}")
            return (True, exe_path)
        
        # Check if executable is in PATH
        found = shutil.which(exe_path)
        if not found:
            return (False, f"CAMotics EXE not in PATH: {exe_path}\nPlease set absolute path in config.yaml → paths.camotics_exe")
        return (True, found)

    def quick_sim(self, code_text: str) -> Tuple[bool, str]:
        """Launch the prepared preview after the operator has approved any changes."""
        exe = (self.cfg.get('paths') or {}).get('camotics_exe', 'camotics.exe')

        # Validate executable
        valid, exe_path = self._validate_exe_path(exe)
        if not valid:
            return (False, exe_path)

        try:
            # Create temp directory if needed
            temp_dir = os.path.dirname(self.tmp_file)
            os.makedirs(temp_dir, exist_ok=True)

            # Write to temp file
            try:
                with open(self.tmp_file, "w", encoding="utf-8", newline="") as f:
                    f.write(code_text)
            except IOError as e:
                return (False, f"Error writing temp file: {e}")
            
            # Check if CAMotics is still running
            if self.process:
                try:
                    poll_result = self.process.poll()
                    if poll_result is None:
                        # Process is still running - terminate it
                        self.process.terminate()
                        try:
                            self.process.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            # Force kill if terminate didn't work
                            self.process.kill()
                            self.process.wait()
                except (OSError, subprocess.SubprocessError) as e:
                    return (False, f"Error terminating CAMotics: {e}")
            
            # Start CAMotics
            try:
                self.process = subprocess.Popen(
                    [exe_path, self.tmp_file], 
                    shell=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL
                )
            except FileNotFoundError:
                return (False, f"CAMotics EXE not found: {exe_path}")
            except PermissionError:
                return (False, f"No permission to execute: {exe_path}")
            except OSError as e:
                return (False, f"OS error starting CAMotics: {e}")
            
            return (True, "CAMotics preview started")
            
        except Exception as e:
            return (False, f"Unexpected error: {type(e).__name__}: {str(e)}")

    def save_and_copy_to_vm(self, code_text: str, filename: str = "live_test.nc") -> Tuple[bool, str]:
        share = (self.cfg.get('paths') or {}).get('sim_share', '')
        if not share:
            return (False, "No VM share configured. Please set paths.sim_share in config.yaml")
        
        if not os.path.exists(share):
            return (False, f"VM share not reachable: {share}\nPlease check network connection to LinuxCNC VM")
        
        try:
            dest = os.path.join(share, filename)
            with open(dest, "w", encoding="utf-8", newline="") as f:
                f.write(code_text)
            return (True, dest)
        except PermissionError:
            return (False, f"No write permission: {share}")
        except OSError as e:
            return (False, f"File write error: {e}")
        except Exception as e:
            return (False, f"VM Copy error: {type(e).__name__}: {str(e)}")

