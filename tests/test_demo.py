from fastapi.testclient import TestClient
from docagent.main import app


def test_demo_assets_are_public_but_documents_stay_private():
    with TestClient(app) as client:
        response = client.get('/demo')
        assert response.status_code == 200
        assert 'Intelligent Curator Studio' in response.text
        assert 'Charger un exemple' in response.text
        assert client.get('/demo/styles.css').status_code == 200
        script = client.get('/demo/app.js')
        assert script.status_code == 200
        assert "'/api/docagent/v1'" in script.text
        assert client.get('/api/docagent/v1/documents/private').status_code == 401
        assert client.get('/demo/.env').status_code == 404
        assert client.get('/demo/%2e%2e/core/config.py').status_code == 404
