import atexit
import logging
import os
from pathlib import Path
import signal

from flask import Flask, jsonify, request, send_from_directory
from waitress import serve

from .engine import Engine


def create_app(engine):
    app = Flask(__name__, static_folder='static', static_url_path='/static')
    app.config['MAX_CONTENT_LENGTH'] = 8192

    @app.before_request
    def guard():
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            if request.headers.get('X-EncodeHarbor') != '1' or not request.is_json:
                return jsonify(error='Invalid request'), 403
            # Browser same-origin policy plus a non-simple custom header prevents CSRF.
            if request.headers.get('Sec-Fetch-Site') == 'cross-site':
                return jsonify(error='Cross-site request refused'), 403

    @app.after_request
    def headers(response):
        response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.errorhandler(ValueError)
    def invalid(error):
        return jsonify(error=str(error)), 400

    @app.errorhandler(500)
    def failed(error):
        return jsonify(error='The request failed. Check the container logs.'), 500

    @app.get('/')
    def index():
        return send_from_directory(app.static_folder, 'index.html')

    @app.get('/api/health')
    def health():
        healthy = not engine.stop.is_set() and all(t.is_alive() for t in engine.threads)
        return jsonify(status='ok' if healthy else 'stopping'), 200 if healthy else 503

    @app.get('/api/dashboard')
    def dashboard():
        return jsonify(engine.snapshot(request.args.get('status', 'all'), request.args.get('q', '')[:200],
                                       max(1, min(1000000, int(request.args.get('page', 1))))))

    @app.post('/api/settings')
    def settings():
        return jsonify(engine.update_settings(request.get_json()))

    @app.post('/api/scan')
    def scan():
        engine.scan()
        return jsonify(ok=True)

    @app.post('/api/jobs/<int:job_id>/retry')
    def retry(job_id):
        engine.retry(job_id)
        return jsonify(ok=True)

    return app


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    # One process per configuration volume; multiple workers would race over the same jobs.
    import fcntl
    config = Path(os.environ.get('EH_CONFIG', '/config'))
    config.mkdir(parents=True, exist_ok=True)
    lock = (config / 'instance.lock').open('w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('Another EncodeHarbor instance is already using this configuration directory')
    engine = Engine(config, os.environ.get('EH_INPUT', '/input'),
                    os.environ.get('EH_OUTPUT', '/output'), os.environ.get('EH_WORK', '/work'))
    app = create_app(engine)
    engine.start()
    atexit.register(engine.shutdown)

    def shutdown(signum, frame):
        engine.shutdown()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    logging.info('EncodeHarbor listening on :8080.')
    serve(app, host='0.0.0.0', port=8080, threads=6, max_request_body_size=8192, channel_timeout=30)


if __name__ == '__main__':
    main()
