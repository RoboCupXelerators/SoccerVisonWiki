# ============================================================================
# === FILE ROLE ===
#   MisakaNetwork: intra-team WiFi TCP communication (short-connection model).
#   At init, extracts the local IP from `ifconfig wlan0` via regex
#   (strict 0-255 validation) and writes it to the team config SelfIP, then
#   reads the peer RemoteIP/Port (port defaults to 20001); concrete WiFi config
#   (SSID/password/peer address etc.) lives in the team config Settings.Network
#   and is never hardcoded here.
#   Send = open a fresh TCP connection per call and close right after;
#   Receive = a daemon thread in an accept loop, with the newest packet
#   overwriting MessageCache.
# ============================================================================
import socket
import os
import threading
import subprocess,re
from ReasonData import logger,QkJson

# === Intra-team WiFi communication === Send short-connection client /
# ReceiveData daemon service thread / GetReceivedData fetches the latest
# cache; a send failure warns only on the first occurrence (warned debounce).
class MisakaNetwork:
    def __init__(self):
        self.cfg = QkJson()
        result = subprocess.run(['ifconfig','wlan0'], capture_output=True, text=True)
        # if result.returncode == 0:
            # Strictly validate the IP address range (0-255)
        ip_pattern = r'inet ((?:(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\.){3}(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?))'
        match = re.search(ip_pattern, result.stdout)
        if match:
            logger.info(f"IP地址: {match.group(1).upper()}")
            self.cfg.write("WIFI", "SelfIP", match.group(1).upper())
        self.LocalIP = match.group(1).upper()
        self.RemoteIP = self.cfg.read("WIFI","RemoteIP")
        self.Port = self.cfg.read("WIFI","Port")
        self.ListeningPort = self.cfg.read("WIFI","Port")
        self.MessageCache = None
        self.ReceiveDataThread = threading.Thread(target=self.ReceiveData)
        self.ReceiveDataThread.daemon = True  # Daemon thread: ends automatically when the main thread exits
        self.ReceiveDataThread.start()
        self.warned = False


    # === Send (short connection) === Each call creates a fresh TCP connection:
    # connect -> sendall -> close;
    # a peer connection refusal warns only once (debounced) and returns False;
    # no exception is raised to the caller.
    def Send(self,Data:str): # Send data
        ClientSocket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            ClientSocket.connect((self.RemoteIP,self.Port))
            self.warned = False
        except ConnectionRefusedError as e:
            if not self.warned:
                self.warned = True
                logger.warning(e)
            return False
        ClientSocket.sendall(Data.encode('utf-8'))
        ClientSocket.close()

    # === Receive (daemon thread) === Binds the local IP + team-configured port,
    # listen(50);
    # loops accept; each connection recv(1024) until the peer closes, then
    # UTF-8 decodes and overwrites MessageCache (only the newest entry is kept;
    # old data is discarded once overwritten).
    def ReceiveData(self): # Receive data
        ServerSocket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        ServerSocket.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        ServerSocket.bind((self.LocalIP,self.ListeningPort))
        ServerSocket.listen(50)
        while(1):
            ClientSocket,ClientAddr = ServerSocket.accept()
            while(1):
                Data = ClientSocket.recv(1024)
                if not Data:
                    break
                Data = Data.decode('UTF-8')
                self.MessageCache = Data
            ClientSocket.close()
    
    # Get the latest cache (the previous content, or None, when there is no new data).
    def GetReceivedData(self):
        return self.MessageCache
    
# Smoke test: instantiating starts the receive daemon thread.
if __name__ == "__main__":
    a = MisakaNetwork()