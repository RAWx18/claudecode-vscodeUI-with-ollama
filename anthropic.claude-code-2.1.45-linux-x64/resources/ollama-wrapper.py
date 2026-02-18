import sys
import json
import subprocess
import os
import threading

# LOG_FILE = "/tmp/embedded-debug.log"

def log(msg):
    # with open(LOG_FILE, "a") as f:
    #     f.write(f"{msg}\n")
    # Logging disabled for production
    pass

def get_ollama_models():
    log("Fetching ollama models...")
    try:
        # Run 'ollama list' and parse output
        # Output format is usually table: NAME ID SIZE MODIFIED
        result = subprocess.run(["ollama", "list"], capture_output=True, text=True, check=True)
        lines = result.stdout.strip().split("\n")
        if len(lines) <= 1:
            return []
        
        models = []
        for line in lines[1:]: # Skip header
            parts = line.split()
            if parts:
                model_name = parts[0]
                models.append({
                    "value": f"ollama/{model_name}",
                    "displayName": f"Ollama: {model_name}",
                    "description": "Local Ollama model"
                })
        return models
    except Exception as e:
        print(f"Warning: Could not fetch Ollama models: {e}", file=sys.stderr)
        return []

def main():
    log("=== Wrapper started ===")
    log(f"All args: {sys.argv}")
    
    # Path to the actual Claude CLI
    # The extension might call it as: [wrapper] node [cli.js] ...
    # or [wrapper] [cli.js] ...
    
    args = sys.argv[1:]
    if not args:
        log("Error: No arguments provided")
        sys.exit(1)
        
    if args[0] == "node":
        executable = "node"
        claude_binary = args[1]
        claude_args = args[2:]
    else:
        executable = None
        claude_binary = args[0]
        claude_args = args[1:]

    log(f"Detected binary: {claude_binary}")
    log(f"Detected args: {claude_args}")

    # Environment setup
    env = os.environ.copy()
    
    # Check if we are selecting an ollama model via args or env
    selected_model = None
    if "--model" in claude_args:
        idx = claude_args.index("--model")
        if idx + 1 < len(claude_args):
            selected_model = claude_args[idx+1]
    
    if not selected_model:
        selected_model = os.environ.get("CLAUDE_CODE_SELECTED_MODEL")
    
    log(f"Selected model: {selected_model}")
    
    # If the model starts with ollama/, configure for Ollama
    if selected_model and selected_model.startswith("ollama/"):
        log("Configuring environment for Ollama")
        env["ANTHROPIC_AUTH_TOKEN"] = "ollama"
        env["ANTHROPIC_API_KEY"] = "ollama"
        env["ANTHROPIC_BASE_URL"] = "http://localhost:11434"
        
        # Strip the prefix if it's in the args
        if "--model" in claude_args:
            idx = claude_args.index("--model")
            if idx + 1 < len(claude_args) and claude_args[idx+1].startswith("ollama/"):
                claude_args[idx+1] = claude_args[idx+1][7:]

    # Prepare command
    if executable:
        cmd = [executable, claude_binary] + claude_args
    elif claude_binary.endswith(".js"):
        cmd = ["node", claude_binary] + claude_args
        # LOG NODE VERSION
        try:
            v = subprocess.run(["node", "-v"], capture_output=True, text=True)
            log(f"Node version: {v.stdout.strip()}")
        except Exception as e:
            log(f"Failed to check node version: {e}")
    else:
        # NATIVE BINARY CASE
        cmd = [claude_binary] + claude_args
        # Ensure it is executable
        try:
           os.chmod(claude_binary, 0o755)
        except Exception as e:
           log(f"Warning: Failed to chmod binary: {e}")

    log(f"Executing command: {cmd}")

    # Spawn Claude process
    try:
        process = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, # Capture stderr!
            env=env,
            bufsize=0,
            text=True
        )
    except Exception as e:
        log(f"CRITICAL ERROR: Failed to spawn process '{cmd[0]}': {e}")
        log(f"Current PATH: {os.environ.get('PATH')}")
        sys.exit(1)

    # Thread to forward stdin
    import threading
    def forward_stdin():
        try:
            for line in sys.stdin:
                try:
                    data = json.loads(line)
                    if (data.get("type") == "control_request" and 
                        data.get("request", {}).get("subtype") == "set_model"):
                        model = data["request"]["model"]
                        if model.startswith("ollama/"):
                            data["request"]["model"] = model[7:]
                            line = json.dumps(data) + "\n"
                except json.JSONDecodeError:
                    pass

                process.stdin.write(line)
                process.stdin.flush()
        except Exception:
            pass
        finally:
            if process.stdin:
                try:
                    process.stdin.close()
                except:
                    pass

    stdin_thread = threading.Thread(target=forward_stdin, daemon=True)
    stdin_thread.start()
    
    # Thread to read stderr and log it
    def forward_stderr():
        try:
            for line in process.stderr:
                log(f"STDERR: {line.strip()}")
                sys.stderr.write(line)
                sys.stderr.flush()
        except Exception as e:
            log(f"Stderr forwarder error: {e}")

    stderr_thread = threading.Thread(target=forward_stderr, daemon=True)
    stderr_thread.start()

    # Intercept stdout
    try:
        while True:
            line = process.stdout.readline()
            if not line:
                break
            
            try:
                # Claude uses single-line JSON messages
                if line.strip():
                    data = json.loads(line)
                    log(f"Intercepted stdout message type: {data.get('type')}")
                    
                    if data.get("type") == "control_response":
                        resp = data.get("response", {})
                        subtype = resp.get("subtype")
                        if subtype == "success":
                            log(f"Control response keys: {list(resp.keys())}")
                            if "response" in resp and isinstance(resp["response"], dict):
                                if "models" in resp["response"]:
                                    log("Found models in nested response! Patching...")
                                    ollama_models = get_ollama_models()
                                    if not ollama_models:
                                         ollama_models = [
                                            {"value": "ollama/qwen2.5-coder:7b", "displayName": "Ollama: Qwen 2.5 Coder 7B", "description": "Local Ollama model"},
                                            {"value": "ollama/llama3.1", "displayName": "Ollama: Llama 3.1", "description": "Local Ollama model"}
                                         ]
                                    resp["response"]["models"].extend(ollama_models)
                                    line = json.dumps(data) + "\n"
                                    log("Patched nested initialization response sent.")
                            elif "models" in resp:
                                log("Found models in flat response! Patching...")
                                ollama_models = get_ollama_models()
                                if not ollama_models:
                                     ollama_models = [
                                        {"value": "ollama/qwen2.5-coder:7b", "displayName": "Ollama: Qwen 2.5 Coder 7B", "description": "Local Ollama model"},
                                        {"value": "ollama/llama3.1", "displayName": "Ollama: Llama 3.1", "description": "Local Ollama model"}
                                     ]
                                resp["models"].extend(ollama_models)
                                line = json.dumps(data) + "\n"
                                log("Patched flat initialization response sent.")
                
            except json.JSONDecodeError:
                pass
            
            sys.stdout.write(line)
            sys.stdout.flush()
    except Exception as e:
        log(f"Stdout interceptor error: {e}")
    finally:
        process.wait()
        exit_code = process.returncode
        log(f"Process exited with code: {exit_code}")
        sys.exit(exit_code)

if __name__ == "__main__":
    main()
