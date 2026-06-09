import os
import sys
import time
import uuid
import socket
import platform
import requests
import psutil

# ==========================================
# CONFIGURATION
# ==========================================
SERVER_URL = "https://grid-backend-bice.vercel.app"
HEARTBEAT_INTERVAL = 10
NODE_ID_FILE = "node_id.txt"
REQUEST_TIMEOUT = 5

# Try to import pynvml for NVIDIA GPU detection
try:
    import pynvml
    HAS_PYNVML = True
except ImportError:
    HAS_PYNVML = False


def get_or_create_node_id() -> str:
    """
    Retrieves the persistent node ID from node_id.txt.
    If the file does not exist, a new UUID4 is generated and saved.
    """
    if os.path.exists(NODE_ID_FILE):
        try:
            with open(NODE_ID_FILE, "r", encoding="utf-8") as f:
                node_id = f.read().strip()
            if node_id:
                print(f"[INFO] Node ID loaded: {node_id}")
                return node_id
        except Exception as e:
            print(f"[ERROR] Failed to read {NODE_ID_FILE}: {e}")

    # Generate a new persistent UUID if loading fails or file doesn't exist
    node_id = str(uuid.uuid4())
    try:
        with open(NODE_ID_FILE, "w", encoding="utf-8") as f:
            f.write(node_id)
        print(f"[INFO] Generated and saved new Node ID: {node_id}")
    except Exception as e:
        print(f"[ERROR] Failed to write {NODE_ID_FILE}: {e}")
        
    return node_id


def get_gpu_info() -> tuple[str | None, float | None]:
    """
    Attempts to detect an NVIDIA GPU using pynvml.
    Returns a tuple of (gpu_name, gpu_vram_gb). Falls back to (None, None).
    """
    if not HAS_PYNVML:
        return None, None

    try:
        pynvml.nvmlInit()
        # Check if any NVML compatible devices are present
        device_count = pynvml.nvmlDeviceGetCount()
        if device_count == 0:
            pynvml.nvmlShutdown()
            return None, None

        # Gather metrics from the primary GPU device (index 0)
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        
        # Extract and safely decode GPU name
        gpu_name_raw = pynvml.nvmlDeviceGetName(handle)
        gpu_name = gpu_name_raw.decode('utf-8') if isinstance(gpu_name_raw, bytes) else str(gpu_name_raw)
        
        # Calculate memory capacity in Gigabytes
        mem_info = pynvml.nvmlDeviceGetMemoryInfo(handle)
        gpu_vram_gb = round(mem_info.total / (1024 ** 3), 2)
        
        pynvml.nvmlShutdown()
        return gpu_name, gpu_vram_gb
    except Exception:
        # Gracefully swallow errors to fall back if NVML drivers are broken/missing
        return None, None


def get_system_hardware_info() -> dict:
    """
    Gathers static hardware and environmental specs from the host system.
    """
    gpu_name, gpu_vram_gb = get_gpu_info()
    
    return {
        "hostname": socket.gethostname(),
        "os": f"{platform.system()} {platform.release()}",
        "cpu_count": psutil.cpu_count(logical=True) or 1,
        "ram_gb": round(psutil.virtual_memory().total / (1024 ** 3), 2),
        "gpu_name": gpu_name,
        "gpu_vram_gb": gpu_vram_gb
    }


def register_node(node_id: str, hardware_info: dict) -> None:
    """
    Registers the node with the central coordinator. 
    Retries indefinitely every 10 seconds until successful.
    """
    register_url = f"{SERVER_URL.rstrip('/')}/register"
    payload = {
        "node_id": node_id,
        **hardware_info
    }

    while True:
        try:
            response = requests.post(register_url, json=payload, timeout=REQUEST_TIMEOUT)
            if response.status_code == 200:
                print("[INFO] Registration successful")
                return
            else:
                print(f"[ERROR] Request failed with status code {response.status_code}")
        except requests.RequestException:
            print("[WARNING] Server unavailable. Retrying registration in 10 seconds...")
        
        time.sleep(10)


def heartbeat_loop(node_id: str) -> None:
    """
    Continuously updates the coordinator with transient system resource usage profiles.
    Runs indefinitely matching the configured interval rhythm.
    """
    heartbeat_url = f"{SERVER_URL.rstrip('/')}/heartbeat"
    
    # Initialize psutil CPU percent check to avoid an initial 0.0 reading
    psutil.cpu_percent(interval=None)

    while True:
        # Pause execution execution for the assigned cadence window
        time.sleep(HEARTBEAT_INTERVAL)

        # Collect live usage metrics
        cpu_usage = psutil.cpu_percent()
        ram_usage = psutil.virtual_memory().percent

        payload = {
            "node_id": node_id,
            "cpu_usage": cpu_usage,
            "ram_usage": ram_usage
        }

        try:
            response = requests.post(heartbeat_url, json=payload, timeout=REQUEST_TIMEOUT)
            if response.status_code == 200:
                print("[INFO] Heartbeat sent")
            else:
                print(f"[ERROR] Request failed with status code {response.status_code}")
        except requests.RequestException:
            print("[WARNING] Server unavailable. Skipping current heartbeat frame...")


def main() -> None:
    """
    Main orchestrator entry execution path.
    """
    print("=" * 50)
    print("STARTING DEVVINCII GRID AGENT...")
    print("=" * 50)

    # Resolve persistent identity and build hardware baseline
    node_id = get_or_create_node_id()
    hardware_info = get_system_hardware_info()

    # Log initial startup profile output summary
    print(f"Node ID:      {node_id}")
    print(f"Hostname:     {hardware_info['hostname']}")
    print(f"OS:           {hardware_info['os']}")
    print(f"CPU Count:    {hardware_info['cpu_count']}")
    print(f"RAM capacity: {hardware_info['ram_gb']} GB")
    print(f"GPU Model:    {hardware_info['gpu_name']}")
    print(f"GPU VRAM:     {hardware_info['gpu_vram_gb']} GB")
    print("=" * 50)

    # Perform handshake blocking flow
    register_node(node_id, hardware_info)

    # Begin telemetric heartbeat transmission sequence loop
    heartbeat_loop(node_id)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[INFO] Agent shutdown sequence initiated by user request.")
        sys.exit(0)