from http.server import BaseHTTPRequestHandler, HTTPServer
from time import sleep


class RequestHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        print("Получил запрос", self.path)
        self.send_response(200)
        if self.path == "/slow":
            sleep(12)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"hello from handler\n")


server = HTTPServer(("127.0.0.1", 8090), RequestHandler)
server.serve_forever()