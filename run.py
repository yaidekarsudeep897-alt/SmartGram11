import socket
from app import app
from config import resolve_public_base_url
from database import init_db, seed_reference_data


def detect_lan_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(('8.8.8.8', 80))
            return sock.getsockname()[0]
    except OSError:
        return None


if __name__ == '__main__':
    print("=" * 60)
    print(" SMARTGRAM - Village Development System")
    print(" Digital Governance Platform Connecting Citizens, Panchayats & Admin")
    print("=" * 60)
    init_db()
    seed_reference_data()
    print("Starting server on 0.0.0.0:5000")
    lan_ip = detect_lan_ip()
    if lan_ip:
        print(f"LAN URL (if reachable): http://{lan_ip}:5000")
    try:
        configured_url = resolve_public_base_url()
        if configured_url:
            print(f"Configured Public Base URL: {configured_url}")
    except ValueError as error:
        print(f"Public Base URL Warning: {error}")
    app.run(host='0.0.0.0', port=5000, debug=False)
