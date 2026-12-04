import json, http.server, urllib.parse, sys
n=[0]
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def do_GET(self):
        if self.headers.get("Authorization")!="Bearer good": self.send_response(401); self.end_headers(); return
        n[0]+=1
        if n[0]>13: self.send_response(429); self.end_headers(); self.wfile.write(b"Exceeded daily limit"); return
        q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        d=q.get("dimension1",[None])[0]
        info=[{"sessionsCount":"5", **({d:"x"} if d else {}), **({"extra":"1"} if d=="OS" else {})}]
        body=json.dumps([{"metricName":"Traffic","information":info},{"metricName":"DeadClickCount","information":[{"subTotal":"2"}]}]).encode()
        self.send_response(200); self.end_headers(); self.wfile.write(body)
http.server.HTTPServer(("127.0.0.1",8899),H).serve_forever()
