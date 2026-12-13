"""Synthetic-only headless REST transport. Loopback bearer-token demo, not SSO.
Config file contains token ENV NAMES, never secrets. No UI/CORS, no arbitrary SQL.
"""
import hmac,http.server,json,re,socket
from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore
from .core import Invalid,Conflict
from .http_contract import ROUTE_PATTERN
from .studio import Denied

def unique_pairs(pairs):
    result={}
    for k,v in pairs:
        if k in result:raise ValueError('Duplicate JSON key')
        result[k]=v
    return result

def reject_constant(s):raise ValueError('Nonfinite JSON')

class _BoundedThreadingHTTPServer(http.server.ThreadingHTTPServer):
    """Bound request threads and pending accepted sockets under burst traffic."""
    def __init__(self, address, handler, *, max_workers=256, max_pending=2048):
        if type(max_workers) is not int or not 1 <= max_workers <= 512:
            raise Invalid('Invalid HTTP worker limit')
        if type(max_pending) is not int or not 0 <= max_pending <= 8192:
            raise Invalid('Invalid HTTP pending request limit')
        self.max_workers=max_workers;self.max_pending=max_pending
        self._request_executor=ThreadPoolExecutor(max_workers=max_workers,thread_name_prefix='oe-http')
        self._request_slots=BoundedSemaphore(max_workers+max_pending)
        super().__init__(address,handler)
    def process_request(self,request,client_address):
        self._request_slots.acquire()
        try:self._request_executor.submit(self._run_request,request,client_address)
        except BaseException:
            self._request_slots.release();self.shutdown_request(request);raise
    def _run_request(self,request,client_address):
        try:super().process_request_thread(request,client_address)
        finally:self._request_slots.release()
    def server_close(self):
        self._request_executor.shutdown(wait=True,cancel_futures=False)
        http.server.HTTPServer.server_close(self)


def make_server(service,tokens,port=0,*,max_workers=256,max_pending=2048):
    if not tokens or any(not isinstance(t,str) or not 32<=len(t)<=512 or not t.isascii() or any(c.isspace() for c in t) for t in tokens.values()) or len(set(tokens.values()))!=len(tokens):raise Invalid('Unique demo tokens of at least 32 characters required')
    tokens=dict(tokens)
    class Handler(http.server.BaseHTTPRequestHandler):
        def setup(self):
            super().setup();self.connection.settimeout(5)
        def log_message(self,*args):pass
        def send_json(self,status,data):
            body=json.dumps(data,ensure_ascii=False,allow_nan=False).encode()
            try:
                self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Connection','close');self.end_headers();self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, socket.timeout):
                # A client that times out or disconnects must not trigger a second
                # response attempt or dump a traceback into the server log.
                return None
        def do_POST(self):
            if self.headers.get_all('Host')!=[f'127.0.0.1:{self.server.server_port}']:return self.send_json(403,{'error':'host_denied'})
            auth=self.headers.get_all('Authorization') or []
            if len(auth)!=1 or not auth[0].startswith('Bearer '):return self.send_json(401,{'error':'unauthorized'})
            value=auth[0][7:];principal=None
            if not value.isascii() or len(value)>512:return self.send_json(401,{'error':'unauthorized'})
            for p,t in tokens.items():
                if hmac.compare_digest(value,t):principal=p
            if principal is None:return self.send_json(401,{'error':'unauthorized'})
            m=ROUTE_PATTERN.fullmatch(self.path)
            if not m:return self.send_json(404,{'error':'not_found'})
            try:
                lengths=self.headers.get_all('Content-Length') or []
                if len(lengths)!=1 or self.headers.get('Transfer-Encoding') or self.headers.get_all('Content-Type')!=['application/json'] or not re.fullmatch('[0-9]{1,5}',lengths[0]) or not 1<=int(lengths[0])<=32768:raise Invalid('Invalid request framing')
                data=json.loads(self.rfile.read(int(lengths[0])),object_pairs_hook=unique_pairs,parse_constant=reject_constant)
                return self.send_json(200,service.call(principal,m.group('project'),m.group('operation'),data))
            except Denied:return self.send_json(403,{'error':'access_denied'})
            except Conflict:return self.send_json(409,{'error':'revision_conflict'})
            except (ValueError,TypeError,KeyError,AttributeError,RecursionError,UnicodeError):return self.send_json(400,{'error':'invalid_request'})
            except socket.timeout:return self.send_json(408,{'error':'request_timeout'})
            except Exception:return self.send_json(500,{'error':'internal_failure'})
        def do_GET(self):return self.send_json(404,{'error':'not_found'})
    return _BoundedThreadingHTTPServer(('127.0.0.1',port),Handler,
                                       max_workers=max_workers,max_pending=max_pending)

def main():
    from .runtime_api import main as integrated_runtime_main
    integrated_runtime_main()
if __name__=='__main__':main()
