$env:APP_PORT = if ($env:APP_PORT) { $env:APP_PORT } else { "8765" }
conda run -n lingua-reader python app.py

