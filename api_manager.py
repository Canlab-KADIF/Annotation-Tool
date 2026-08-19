from flask import Flask, request, jsonify, send_file, Response
import subprocess
import os
import queue
import threading
import time
import logging
import tarfile
import requests
import io
import zipfile
import json
from tqdm import tqdm
from waitress import serve

app = Flask(__name__)

# Configuration
# Values are read from the .env file next to this script (see .env.example),
# falling back to environment variables and then to local-friendly defaults.
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def _read_env_file(path):
    """Parse a simple KEY=VALUE .env file, resolving ${VAR} back-references."""
    values = {}
    try:
        with io.open(path, encoding="utf-8") as env_file:
            for line in env_file:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                value = value.strip().strip("\"'")
                for name, resolved in values.items():
                    value = value.replace("${%s}" % name, resolved)
                values[key.strip()] = value
    except FileNotFoundError:
        pass
    return values


_ENV_FILE = _read_env_file(os.path.join(_SCRIPT_DIR, ".env"))


def _env(key, default):
    """.env wins over the process environment, so that generic names such as
    USERNAME do not pick up the shell's own value."""
    return _ENV_FILE.get(key) or os.environ.get(key) or default


PIPELINE_SCRIPT = _env("PIPELINE_SCRIPT", os.path.join(_SCRIPT_DIR, "run_pipeline_v2.sh"))
SERVER_STORAGE = _env("MOUNTED_DATA_PATH", os.path.join(_SCRIPT_DIR, "annotation_tool"))
PROCESSING_QUEUE = queue.Queue()

API_SERVER_IP = _env("HOST_IP", "localhost")
# Xtreme1 backend configuration
XTREME1_BASE_URL = _env("BASE_URL", f"http://{API_SERVER_IP}:8190")
XTREME1_USERNAME = _env("USERNAME", "admin@example.com")
XTREME1_PASSWORD = _env("PASSWORD", "")

# GKES server configuration
GKES_SERVER_URL = _env("GKES_SERVER_URL", "http://localhost:8080")

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# Global token cache
xtreme1_token = None
token_lock = threading.Lock()

def login_to_xtreme1():
    """Login to Xtreme1 backend and get token"""
    global xtreme1_token
    
    with token_lock:
        try:
            login_url = f"{XTREME1_BASE_URL}/api/user/login"
            payload = {
                "username": XTREME1_USERNAME,
                "password": XTREME1_PASSWORD
            }
            
            response = requests.post(login_url, json=payload, timeout=10)
            response.raise_for_status()
            data = response.json()
            
            if data.get("code") == "OK" and data.get("data", {}).get("token"):
                xtreme1_token = data["data"]["token"]
                logger.info("Successfully logged in to Xtreme1 backend")
                return xtreme1_token
            else:
                logger.error(f"Login failed: {data.get('message')}")
                return None
        except Exception as e:
            logger.error(f"Failed to login to Xtreme1: {e}")
            return None

def get_xtreme1_token():
    """Get valid token, refresh if necessary"""
    global xtreme1_token
    
    if not xtreme1_token:
        return login_to_xtreme1()
    return xtreme1_token

def send_status_to_server(dataset_name, status):
    """Send status update to server"""
    try:
        url = f"{GKES_SERVER_URL}/autolabeling/status/update"
        payload = {
            "who": "AnnotationTool",
            "dataset": dataset_name,
            "status": status
        }
        
        logger.info(f"Sending status update to server: {dataset_name} - {status}")
        
        response = requests.post(url, json=payload, timeout=10)
        
        if response.status_code == 200:
            logger.info(f"Successfully sent status update for {dataset_name}")
            return True
        else:
            logger.warning(f"Failed to send status update: {response.status_code} - {response.text}")
            return False
            
    except Exception as e:
        logger.error(f"Error sending status to server: {e}")
        return False

@app.route('/api/downloadAnnotationRequest', methods=['GET'])
def download_annotation_request():
    """Download annotations following bulk_export_gui.py logic (supports SCENEs and Models)"""
    try:
        dataset_name = request.args.get('datasetName')
        if not dataset_name:
            return jsonify({"error": "Missing datasetName parameter"}), 400
            
        logger.info(f"downloadAnnotationRequest (v3 - GUI Logic) for: {dataset_name}")
        
        # force=true 면 기존 파일을 무시하고 새로 압축합니다.
        force_rearchive = request.args.get('force', 'false').lower() == 'true'
            
        # --- [지연 제거 로직] 브라우저 접속 시 즉각 응답 ---
        cache_dir = os.path.join(os.getcwd(), "temp_exports")
        os.makedirs(cache_dir, exist_ok=True)
        cache_path = os.path.join(cache_dir, f"{dataset_name}_annotations.tar")
        
        # force가 아니고(브라우저 요청), 1분 이내 생성된 파일이 있다면 즉시 전송 (3초 지연 제거)
        if not force_rearchive and os.path.exists(cache_path):
            file_age = time.time() - os.path.getmtime(cache_path)
            if file_age < 60: # 1분 이내 최신 파일
                logger.info(f"Serving fresh TAR for {dataset_name} (age: {int(file_age)}s) - FAST PATH")
                return send_file(cache_path, mimetype='application/x-tar', as_attachment=True, download_name=f"{dataset_name}_annotations.tar")
        
        # force 요청이면 기존 파일 삭제 후 새로 압축 시작
        if force_rearchive and os.path.exists(cache_path):
            os.remove(cache_path)
        # -----------------------------------------------

        token = get_xtreme1_token()
        if not token:
            return jsonify({"error": "Failed to authenticate with Xtreme1"}), 401
        
        headers = {"Authorization": f"Bearer {token}"}

        # 1. Get Dataset ID
        find_res = requests.get(f"{XTREME1_BASE_URL}/api/dataset/findByNames", headers=headers, params={"names": dataset_name}, timeout=10)
        datasets = find_res.json().get("data", [])
        if not datasets:
            return jsonify({"error": f"Dataset not found: {dataset_name}"}), 404
        dataset_id = datasets[0].get("id")

        # 2. Fetch all Data IDs (including expanding SCENEs)
        logger.info(f"Fetching data items for dataset {dataset_id}...")
        all_data_ids = []
        page_num = 1
        while True:
            params = {"datasetId": dataset_id, "pageNum": page_num, "pageSize": 500}
            resp = requests.get(f"{XTREME1_BASE_URL}/api/data/findByPage", headers=headers, params=params, timeout=20)
            if resp.status_code != 200: break
            
            page_data = resp.json().get("data", {})
            items = page_data.get("list", [])
            if not items: break
            
            for item in items:
                logger.info(f"Item: {item.get('name')}, Type: {item.get('type')}")
                if item.get("type") == "SCENE":
                    # Fetch all children (SINGLE_DATA) for this SCENE
                    child_params = {"datasetId": dataset_id, "parentId": item["id"], "pageSize": 1000}
                    child_resp = requests.get(f"{XTREME1_BASE_URL}/api/data/findByPage", headers=headers, params=child_params, timeout=10)
                    if child_resp.status_code == 200:
                        children = child_resp.json().get("data", {}).get("list", [])
                        all_data_ids.extend([c["id"] for c in children])
                else:
                    all_data_ids.append(item["id"])
            
            if len(all_data_ids) >= page_data.get("total", 0): break
            if page_num * 500 >= page_data.get("total", 0): break
            page_num += 1

        if not all_data_ids:
            return jsonify({"error": "No data items found in this dataset"}), 404

        # 3. Build Model ID to Name mapping for better folder names
        model_name_map = {}
        try:
            source_res = requests.get(f"{XTREME1_BASE_URL}/api/modelRun/getDatasetResultSources/{dataset_id}", headers=headers, timeout=10)
            model_sources = source_res.json().get("data", [])
            for s in model_sources:
                s_id = s.get("sourceId")
                s_name = s.get("sourceName")
                if s_id is not None:
                    model_name_map[s_id] = s_name if s_name else str(s_id)
        except Exception as e:
            logger.warning(f"Failed to fetch model sources for mapping: {e}")

        # Simple cleanup: remove any files older than 1 hour to save space
        try:
            now = time.time()
            for f in os.listdir(cache_dir):
                fp = os.path.join(cache_dir, f)
                if os.stat(fp).st_mtime < now - 3600:
                    os.remove(fp)
                    logger.info(f"Cleaned up old cache file: {f}")
        except: pass

        # 5. Fetch Annotations and Tar to Disk (Caching)
        import tarfile
        import json
        
        logger.info(f"Generating new annotation TAR for {dataset_name}...")
        with tarfile.open(cache_path, mode='w') as tar:
            batch_size = 100
            for i in range(0, len(all_data_ids), batch_size):
                batch = all_data_ids[i:i+batch_size]
                exp_params = {"datasetId": dataset_id, "dataIds": ",".join(map(str, batch))}
                
                exp_res = requests.get(f"{XTREME1_BASE_URL}/api/data/getDataAndResult", headers=headers, params=exp_params, timeout=30)
                if exp_res.status_code != 200: continue
                
                exp_data = exp_res.json().get("data", {})
                results = exp_data.get("results", [])
                data_list = exp_data.get("data", [])
                data_id_to_name = {d["dataId"]: d["name"] for d in data_list}
                
                for res in results:
                    d_id = res.get("dataId")
                    d_name = data_id_to_name.get(d_id, f"unknown_{d_id}")
                    # print("res: ", res)
                    
                    # Folder structure based on sourceName (e.g., GROUND_TRUTH, MODEL/20260119232054)
                    folder_path = res.get("sourceName", res.get("source_name", "UNKNOWN"))

                    json_data = json.dumps(res, indent=4, ensure_ascii=False).encode('utf-8')
                    full_file_path = f"{dataset_name}/{folder_path}/{d_name}.json"
                    
                    tar_info = tarfile.TarInfo(name=full_file_path)
                    tar_info.size = len(json_data)
                    tar_info.mtime = time.time()
                    tar.addfile(tar_info, io.BytesIO(json_data))

        logger.info(f"Hierarchical Annotation TAR saved to cache: {cache_path}")
        return send_file(
            cache_path,
            mimetype='application/x-tar',
            as_attachment=True,
            download_name=f"{dataset_name}_annotations.tar"
        )

    except Exception as e:
        logger.error(f"Error in downloadAnnotationRequest: {e}")
        return jsonify({"error": str(e)}), 500

@app.route('/api/downloadRawSensorRequest', methods=['GET'])
def download_raw_sensor_request():
    """Download the extracted raw sensor data as a zip file"""
    try:
        raw_names = request.args.get('datasetName', '')
        dataset_names = [n.strip() for n in raw_names.split(',') if n.strip()]
        
        if not dataset_names:
            return jsonify({"error": "Missing datasetName parameter"}), 400
            
        # Take the first one if multiple are provided (client should call multiple times for separate downloads)
        dataset_name = dataset_names[0]
        logger.info(f"downloadRawSensorRequest for: {dataset_name}")
        
        # Get token
        token = get_xtreme1_token()
        if not token:
            return jsonify({"error": "Failed to authenticate with Xtreme1"}), 401
        
        headers = {"Authorization": f"Bearer {token}"}

        # 1. Get Dataset ID by Name
        find_url = f"{XTREME1_BASE_URL}/api/dataset/findByNames"
        find_res = requests.get(find_url, headers=headers, params={"names": dataset_name}, timeout=10)
        if find_res.status_code != 200:
            return jsonify({"error": "Failed to call Xtreme1 API"}), find_res.status_code
        datasets = find_res.json().get("data", [])
        if not datasets:
            return jsonify({"error": f"Dataset not found: {dataset_name}"}), 404
        dataset_id = datasets[0].get("id")
        
        # 2. Get Download URL
        download_url_api = f"{XTREME1_BASE_URL}/api/data/downloadOriginalZip"
        download_res = requests.get(download_url_api, headers=headers, params={"datasetId": dataset_id}, timeout=10)
        if download_res.status_code != 200:
            return jsonify({"error": "Failed to get download URL"}), download_res.status_code
        urls = download_res.json().get("data", [])
        if not urls:
            return jsonify({"error": "No download URLs returned"}), 404
        
        target_url = urls[0]
        if target_url.startswith("/") and not target_url.startswith("http"):
            target_url = f"{XTREME1_BASE_URL}{target_url}"

        # 3. Proxy streaming
        from flask import Response
        def stream_file():
            with requests.get(target_url, stream=True, timeout=60) as r:
                r.raise_for_status()
                for chunk in r.iter_content(chunk_size=8192):
                    if chunk: yield chunk

        # Try to get file size for better progress bar in browser
        content_length = None
        content_type = 'application/zip'
        try:
            r_head = requests.head(target_url, timeout=5)
            if r_head.status_code == 200:
                content_length = r_head.headers.get('Content-Length')
                content_type = r_head.headers.get('Content-Type', content_type)
        except:
            pass

        response_headers = {
            "Content-Disposition": f"attachment; filename={dataset_name}_raw.zip",
        }
        if content_length and int(content_length) > 0:
            response_headers["Content-Length"] = content_length

        return Response(stream_file(), headers=response_headers, mimetype=content_type)
        
    except Exception as e:
        logger.error(f"Error in downloadRawSensorRequest: {e}")
        return jsonify({"error": str(e)}), 500

def run_command_with_logging(command, cwd=None):
    """Runs a command and streams its output to the logger."""
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, # Merge stderr into stdout
            text=True,
            cwd=cwd,
            bufsize=1, # Line buffered
            universal_newlines=True
        )
        
        # Read output line by line
        for line in process.stdout:
            logger.info(f"[{command[0]}] {line.strip()}")
            
        process.wait()
        return process.returncode
    except Exception as e:
        logger.error(f"Failed to execute command {' '.join(command)}: {e}")
        return -1

def ensure_roscore_running():
    """Check if roscore is running, start it if not."""
    try:
        # Check if roscore is already running by trying to connect
        result = subprocess.run(
            ["rostopic", "list"],
            capture_output=True,
            timeout=2
        )
        if result.returncode == 0:
            logger.info("ROS master is already running")
            return True
    except (subprocess.TimeoutExpired, Exception):
        pass
    
    # Start roscore in background
    logger.info("Starting roscore...")
    try:
        roscore_process = subprocess.Popen(
            ["roscore"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True
        )
        # Wait a bit for roscore to start
        time.sleep(3)
        
        # Verify it started
        result = subprocess.run(
            ["rostopic", "list"],
            capture_output=True,
            timeout=2
        )
        if result.returncode == 0:
            logger.info("ROS master started successfully")
            return True
        else:
            logger.error("Failed to start ROS master")
            return False
    except Exception as e:
        logger.error(f"Error starting roscore: {e}")
        return False

def process_queue():
    """Background worker to process items from the queue."""
    while True:
        try:
            # Get item from queue (blocking)
            item = PROCESSING_QUEUE.get()
            folder_path = item.get('folderPath')
            dataset_name = item.get('datasetName')
            dataset_type = item.get('datasetType', 'LIDAR_FUSION')
            
            # Auto-populate dataset_name from folder_path if not provided
            if not dataset_name:
                dataset_name = os.path.basename(os.path.normpath(folder_path))
            
            logger.info(f"Processing task for: {folder_path}")
            logger.info(f"Dataset name: {dataset_name}, Type: {dataset_type}")

            # NOTE: the legacy SCP + extractor pipeline that used to live here
            # was removed; the flow below drives the pipeline directly.

            # ============================= TEMPRORAY =============================
            total_cnt = 30
            # Send "Processing" every 2s for 10s (5 times)
            state_update_payload = {
                "who": "AnnotationTool",
                "dataset": dataset_name
            }
            state_update_payload["status"] = "Processing"
            test_state_update_url = f"{GKES_SERVER_URL}/api/autolabeling/status/update"            
            for i in range(total_cnt):
                try:
                    requests.post(test_state_update_url, json=state_update_payload, timeout=5)
                    logger.info(f"API Sent (Processing {i+1}/{total_cnt}): {dataset_name}")
                except Exception as e:
                    logger.error(f"API Error: {e}")
                time.sleep(2)
            
            # Send "Not Verified" every 2s for 5s (3 times)
            state_update_payload["status"] = "Not Verified"
            for i in range(3):
                try:
                    requests.post(test_state_update_url, json=state_update_payload, timeout=5)
                    logger.info(f"API Sent (Not Verified {i+1}/3): {dataset_name}")
                except Exception as e:
                    logger.error(f"API Error: {e}")
                time.sleep(2)
            # ============================= Temporary Test Code End =============================

        except Exception as e:
            logger.error(f"Error in background worker: {e}")
        finally:
            PROCESSING_QUEUE.task_done()

# Start background thread
worker_thread = threading.Thread(target=process_queue, daemon=True)
worker_thread.start()

@app.route('/api/datasetUploadComplete', methods=['POST'])
def dataset_upload_complete():
    try:
        data = request.get_json()
        if not data:
            return jsonify({"error": "No JSON data provided"}), 400

        folder_path = data.get('folderPath')
        dataset_name = data.get('datasetName')
        dataset_type = data.get('datasetType', 'LIDAR_FUSION')

        # if not dataset_name and folder_path:
        #     dataset_name = os.path.basename(os.path.normpath(folder_path))

        # if not folder_path:
        #      return jsonify({"error": "Missing 'folderPath'"}), 400
        
        # if not dataset_name:
        #      return jsonify({"error": "Missing 'datasetName' and could not infer from path"}), 400
        
        # if not os.path.exists(folder_path):
        #      return jsonify({"error": f"Folder path does not exist: {folder_path}"}), 400

        logger.info(f"Received folder_path: {folder_path}. Adding to queue.")
        logger.info(f"Received upload complete for: {dataset_name}. Adding to queue.")
        
        task_item = {
            'folderPath': folder_path,
            'datasetName': dataset_name,
            'datasetType': dataset_type
        }
        PROCESSING_QUEUE.put(task_item)

        return jsonify({
            "status": "success",
            "message": "Dataset added to processing queue",
            "data": task_item
        }), 200

    except Exception as e:
        logger.error(f"Error in endpoint: {e}")
        return jsonify({"error": str(e)}), 500

# NEW DOWNLOAD ENDPOINTS

@app.route('/api/download/getRawData', methods=['GET'])
def get_raw_data():
    """Get raw data path from Xtreme1 backend"""
    try:
        dataset_name = request.args.get('datasetName')
        if not dataset_name:
            return jsonify({"error": "Missing datasetName parameter"}), 400
        
        logger.info(f"getRawData request for: {dataset_name}")
        
        # Get token
        token = get_xtreme1_token()
        if not token:
            return jsonify({"error": "Failed to authenticate with Xtreme1"}), 401
        
        # Call Xtreme1 backend API
        url = f"{XTREME1_BASE_URL}/api/dataset/getRawDataPath"
        headers = {"Authorization": f"Bearer {token}"}
        params = {"datasetName": dataset_name}
        
        response = requests.get(url, headers=headers, params=params, timeout=30)
        
        if response.status_code != 200:
            logger.error(f"Xtreme1 API error: {response.text}")
            return jsonify({"error": "Failed to get raw data path", "details": response.text}), response.status_code
        
        # Return the response from Xtreme1
        return jsonify(response.json()), 200
        
    except Exception as e:
        logger.error(f"Error in getRawData: {e}")
        return jsonify({"error": str(e)}), 500

@app.route('/api/download/getAnnotations', methods=['POST'])
def get_annotations():
    """Get annotation data path from Xtreme1 backend"""
    try:
        data = request.get_json()
        if not data:
            return jsonify({"error": "No JSON data provided"}), 400
        
        dataset_name = data.get('datasetName')
        if not dataset_name:
            return jsonify({"error": "Missing datasetName in request body"}), 400
        
        logger.info(f"getAnnotations request for: {dataset_name}")
        
        # Get token
        token = get_xtreme1_token()
        if not token:
            return jsonify({"error": "Failed to authenticate with Xtreme1"}), 401
        
        # Call Xtreme1 backend API
        url = f"{XTREME1_BASE_URL}/api/dataset/getAnnotationPath"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }
        payload = {"datasetName": dataset_name}
        
        response = requests.post(url, headers=headers, json=payload, timeout=120)
        
        if response.status_code != 200:
            logger.error(f"Xtreme1 API error: {response.text}")
            return jsonify({"error": "Failed to get annotation path", "details": response.text}), response.status_code
        
        # Return the response from Xtreme1
        return jsonify(response.json()), 200
        
    except Exception as e:
        logger.error(f"Error in getAnnotations: {e}")
        return jsonify({"error": str(e)}), 500

@app.route('/api/dataset/status', methods=['GET'])
def get_dataset_status():
    """Get dataset status (model run status) by dataset name and notify autolabeling server"""
    try:
        dataset_name = request.args.get('datasetName')
        if not dataset_name:
            return jsonify({"error": "Missing datasetName parameter"}), 400
        
        notify_autolabeling = request.args.get('notify', 'true').lower() == 'true'
        
        logger.info(f"Status check request for: {dataset_name}")
        
        # Get token
        token = get_xtreme1_token()
        if not token:
            return jsonify({"error": "Failed to authenticate with Xtreme1"}), 401
        
        headers = {"Authorization": f"Bearer {token}"}
        
        # Step 1: Get dataset ID by name
        find_url = f"{XTREME1_BASE_URL}/api/dataset/findByNames"
        params = {"names": dataset_name}
        
        response = requests.get(find_url, headers=headers, params=params, timeout=30)
        
        if response.status_code != 200:
            logger.error(f"Failed to find dataset: {response.text}")
            return jsonify({"error": "Failed to find dataset", "details": response.text}), response.status_code
            
        datasets = response.json().get("data", [])
        if not datasets:
            return jsonify({"status": "NOT_FOUND", "message": "Dataset not found"}), 404
            
        dataset_id = datasets[0].get("id")
        
        # Step 2: Get model runs for this dataset
        run_url = f"{XTREME1_BASE_URL}/api/modelRun/findModelRunRecordByDatasetId/{dataset_id}"
        
        run_response = requests.get(run_url, headers=headers, timeout=30)
        
        if run_response.status_code != 200:
            logger.error(f"Failed to get model runs: {run_response.text}")
            return jsonify({"error": "Failed to get model runs", "details": run_response.text}), run_response.status_code
            
        runs = run_response.json().get("data", [])
        
        if not runs:
            status = "NO_RUNS"
            result = {
                "datasetName": dataset_name,
                "datasetId": dataset_id,
                "status": status,
                "message": "No model runs found for this dataset"
            }
        else:
            # Sort by id descending to get latest run
            runs.sort(key=lambda x: x.get('id', 0), reverse=True)
            latest_run = runs[0]
            
            status = latest_run.get("status")
            
            result = {
                "datasetName": dataset_name,
                "datasetId": dataset_id,
                "status": status,
                "runNo": latest_run.get("runNo"),
                "createdAt": latest_run.get("createdAt")
            }
        
        # Send status to autolabeling server if requested
        if notify_autolabeling:
            # Map Xtreme1 status to autolabeling status
            autolabeling_status = map_status_to_autolabeling(status)
            send_status_to_autolabeling(dataset_name, autolabeling_status)
            result["autolabeling_notified"] = True
        
        return jsonify(result), 200
        
    except Exception as e:
        logger.error(f"Error in get_dataset_status: {e}")
        return jsonify({"error": str(e)}), 500

def map_status_to_autolabeling(xtreme1_status):
    """Map Xtreme1 status to autolabeling server status"""
    status_mapping = {
        "STARTED": "Processing",
        "RUNNING": "Processing",
        "SUCCESS": "Not-Verified",
        "SUCCESS_WITH_ERROR": "Not-Verified",
        "FAILURE": "Error",
        "NO_RUNS": "Processing"
    }
    return status_mapping.get(xtreme1_status, "Processing")

@app.route('/api/test/getModelRunItems', methods=['GET'])
def test_get_model_run_items():
    """Test endpoint to get all ModelRunItems (ModelRunRecords) for a dataset"""
    try:
        dataset_name = request.args.get('datasetName')
        if not dataset_name:
            return jsonify({"error": "Missing datasetName parameter"}), 400
        
        # Get token
        token = get_xtreme1_token()
        if not token:
            return jsonify({"error": "Failed to authenticate with Xtreme1"}), 401
        
        headers = {"Authorization": f"Bearer {token}"}
        
        # Step 1: Get dataset ID by name
        find_url = f"{XTREME1_BASE_URL}/api/dataset/findByNames"
        params = {"names": dataset_name}
        
        logger.info(f"DEBUG: Calling {find_url} with params={params}")
        response = requests.get(find_url, headers=headers, params=params, timeout=30)
        logger.info(f"DEBUG: Response status: {response.status_code}, text: {response.text}")
        
        if response.status_code != 200:
            return jsonify({"error": "Failed to find dataset", "details": response.text}), response.status_code
            
        datasets = response.json().get("data", [])
        if not datasets:
            return jsonify({"status": "NOT_FOUND", "message": "Dataset not found"}), 404
            
        dataset_id = datasets[0].get("id")
        
        # Step 2: Get model runs for this dataset
        run_url = f"{XTREME1_BASE_URL}/api/modelRun/findModelRunRecordByDatasetId/{dataset_id}"
        
        run_response = requests.get(run_url, headers=headers, timeout=30)
        
        model_runs_data = {}
        if run_response.status_code == 200:
            model_runs_data = run_response.json()
        else:
            model_runs_data = {"error": run_response.text, "status": run_response.status_code}

        # Step 3: Get dataset result sources (to check if there are other items)
        sources_url = f"{XTREME1_BASE_URL}/api/modelRun/getDatasetResultSources/{dataset_id}"
        sources_response = requests.get(sources_url, headers=headers, timeout=30)
        
        sources_data = {}
        if sources_response.status_code == 200:
            sources_data = sources_response.json()
        else:
            sources_data = {"error": sources_response.text, "status": sources_response.status_code}
            
        result = {
            "datasetId": dataset_id,
            "modelRunRecords": model_runs_data,
            "datasetResultSources": sources_data
        }
        
        return jsonify(result), 200
        
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/datasetExtractComplete', methods=['POST'])
def trigger_pipeline():
    # Original endpoint kept for reference/backward compatibility if needed
    return jsonify({"message": "This endpoint is legacy/placeholder"}), 200

if __name__ == '__main__':
    logger.info(f"Starting API Server on {API_SERVER_IP}:5000")
    logger.info(f"Server storage: {SERVER_STORAGE}")
    logger.info(f"Xtreme1 backend: {XTREME1_BASE_URL}")
    
    # Initialize token on startup
    login_to_xtreme1()
    
    serve(app, host=API_SERVER_IP, port=5000)
