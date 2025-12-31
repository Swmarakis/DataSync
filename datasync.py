import os
import sys
import time
from PyQt6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QPushButton, 
                             QListWidget, QFileDialog, QLabel, QTextEdit, QProgressBar)
from PyQt6.QtCore import QThread, pyqtSignal
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler
import io
import json
from googleapiclient.errors import HttpError

# Google Drive API setup
SCOPES = ['https://www.googleapis.com/auth/drive']
CREDENTIALS_FILE = 'credentials.json'
TOKEN_FILE = 'token.json'
CONFIG_FILE = 'sync_config.json'

class DriveSync:
    def __init__(self, log_callback=None):
        self.service = None
        self.folder_map = {}
        self.log_callback = log_callback
        self._authenticate()

    def _authenticate(self):
        try:
            creds = None
            if os.path.exists(TOKEN_FILE):
                creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
            if not creds or not creds.valid:
                if not os.path.exists(CREDENTIALS_FILE):
                    raise FileNotFoundError(f"{CREDENTIALS_FILE} not found.")
                flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
                creds = flow.run_local_server(port=0)
                with open(TOKEN_FILE, 'w') as token:
                    token.write(creds.to_json())
            self.service = build('drive', 'v3', credentials=creds)
            if self.log_callback:
                # Safely log email if available, otherwise skip
                email = getattr(creds, 'id_token', {}).get('email', 'unknown') if creds.id_token else 'unknown'
                self.log_callback(f"Authentication successful with account: {email}")
        except Exception as e:
            error_msg = f"Authentication failed: {str(e)}"
            if self.log_callback:
                self.log_callback(error_msg)
            raise Exception(error_msg)

    def get_or_create_folder(self, folder_name):
        if folder_name in self.folder_map:
            return self.folder_map[folder_name]
        try:
            results = self.service.files().list(
                q=f"name='{folder_name}' mimeType='application/vnd.google-apps.folder'",
                spaces='drive',
                fields='files(id, name)'
            ).execute()
            folders = results.get('files', [])
            folder_id = None
            for folder in folders:
                if folder['name'] == folder_name:
                    folder_id = folder['id']
                    if self.log_callback:
                        self.log_callback(f"Found existing folder '{folder_name}' on Google Drive")
                    break
            if not folder_id:
                file_metadata = {
                    'name': folder_name,
                    'mimeType': 'application/vnd.google-apps.folder'
                }
                folder = self.service.files().create(body=file_metadata, fields='id').execute()
                folder_id = folder.get('id')
                if self.log_callback:
                    self.log_callback(f"Created folder '{folder_name}' on Google Drive at My Drive")
            self.folder_map[folder_name] = folder_id
            return folder_id
        except HttpError as e:
            error_msg = f"Failed to get or create folder '{folder_name}': {str(e)}"
            if self.log_callback:
                self.log_callback(error_msg)
            return None

    def upload_file(self, file_path, folder_name):
        try:
            folder_id = self.get_or_create_folder(folder_name)
            if not folder_id:
                return f"Skipping upload of {os.path.basename(file_path)} due to folder error"
            file_name = os.path.basename(file_path)
            if self.log_callback:
                self.log_callback(f"Attempting to upload {file_name} to '{folder_name}'")
            query = f"name='{file_name}' '{folder_id}' in parents"
            results = self.service.files().list(q=query, spaces='drive', fields='files(id)').execute()
            files = results.get('files', [])
            
            media = MediaFileUpload(file_path)
            if files:
                file_id = files[0]['id']
                self.service.files().update(fileId=file_id, media_body=media).execute()
                return f"Updated {file_name} in {folder_name}"
            else:
                file_metadata = {'name': file_name, 'parents': [folder_id]}
                self.service.files().create(body=file_metadata, media_body=media, fields='id').execute()
                return f"Uploaded {file_name} to {folder_name}"
        except HttpError as e:
            return f"Error uploading {file_name} to {folder_name}: {str(e)}"

    def upload_all_files(self, folder_path, folder_name, progress_callback=None):
        messages = []
        if not os.path.exists(folder_path):
            messages.append(f"Folder {folder_path} does not exist locally")
            return messages
        files = [os.path.join(root, f) for root, _, fs in os.walk(folder_path) for f in fs]
        total_files = len(files)
        if total_files == 0:
            messages.append(f"No files found in {folder_path} to upload")
            return messages
        for i, file_path in enumerate(files):
            msg = self.upload_file(file_path, folder_name)
            messages.append(msg)
            if progress_callback:
                progress_callback(int((i + 1) / total_files * 100))
        return messages

    def download_folder(self, folder_name, local_path, progress_callback=None):
        try:
            folder_id = self.get_or_create_folder(folder_name)
            if not folder_id:
                return f"Skipping download of {folder_name} due to folder error"
            query = f"'{folder_id}' in parents"
            results = self.service.files().list(q=query, spaces='drive', fields='files(id, name)').execute()
            files = results.get('files', [])
            if not files:
                return f"No files to download from {folder_name}"
            if not os.path.exists(local_path):
                os.makedirs(local_path)
            total_files = len(files)
            for i, file in enumerate(files):
                file_id = file['id']
                file_name = file['name']
                local_file = os.path.join(local_path, file_name)
                if not os.path.exists(local_file):
                    request = self.service.files().get_media(fileId=file_id)
                    with open(local_file, 'wb') as f:
                        downloader = MediaIoBaseDownload(f, request)
                        done = False
                        while not done:
                            status, done = downloader.next_chunk()
                if progress_callback:
                    progress_callback(int((i + 1) / total_files * 100))
            return f"Downloaded contents of {folder_name} to {local_path}"
        except HttpError as e:
            return f"Error downloading {folder_name} to {local_path}: {str(e)}"

class Watcher(FileSystemEventHandler):
    def __init__(self, drive_sync, folder_name, log_signal):
        self.drive_sync = drive_sync
        self.folder_name = folder_name
        self.log_signal = log_signal

    def on_modified(self, event):
        if not event.is_directory:
            self.log_signal.emit(f"Detected modification: {event.src_path}")
            msg = self.drive_sync.upload_file(event.src_path, self.folder_name)
            self.log_signal.emit(msg)

    def on_created(self, event):
        if not event.is_directory:
            self.log_signal.emit(f"Detected creation: {event.src_path}")
            msg = self.drive_sync.upload_file(event.src_path, self.folder_name)
            self.log_signal.emit(msg)

class SyncThread(QThread):
    log_signal = pyqtSignal(str)
    progress_signal = pyqtSignal(int)

    def __init__(self, folders, drive_sync):
        super().__init__()
        self.folders = folders
        self.drive_sync = drive_sync
        self.observer = Observer()
        self.running = True
        self.watchers_scheduled = False

    def run(self):
        try:
            for folder in self.folders:
                if not self.running:
                    break
                self.log_signal.emit(f"Loading: Syncing {folder}")
                msg = self.drive_sync.download_folder(
                    os.path.basename(folder), 
                    folder, 
                    lambda p: self.progress_signal.emit(p)
                )
                self.log_signal.emit(msg)
                if os.path.exists(folder):
                    watcher = Watcher(self.drive_sync, os.path.basename(folder), self.log_signal)
                    self.observer.schedule(watcher, folder, recursive=True)
                    self.watchers_scheduled = True
                    self.log_signal.emit(f"Watching {folder} for changes")
                else:
                    self.log_signal.emit(f"Folder {folder} not found locally, skipping watcher")
            if self.running and self.watchers_scheduled:
                self.observer.start()
                self.log_signal.emit("Syncing started")
                while self.running:
                    time.sleep(1)
            elif not self.watchers_scheduled:
                self.log_signal.emit("No valid folders to sync")
        except Exception as e:
            self.log_signal.emit(f"Sync thread error: {str(e)}")
        finally:
            if self.observer.is_alive():
                self.observer.stop()
            if self.watchers_scheduled:
                self.observer.join()

    def stop(self):
        self.running = False
        if self.observer.is_alive():
            self.observer.stop()

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("DataSync with Google Drive")
        self.setGeometry(100, 100, 600, 400)

        self.central_widget = QWidget()
        self.setCentralWidget(self.central_widget)
        self.layout = QVBoxLayout(self.central_widget)

        self.label = QLabel("Synced Folders:")
        self.layout.addWidget(self.label)

        self.folder_list = QListWidget()
        self.layout.addWidget(self.folder_list)

        self.add_button = QPushButton("Add Folder")
        self.add_button.clicked.connect(self.add_folder)
        self.layout.addWidget(self.add_button)

        self.remove_button = QPushButton("Remove Selected Folder")
        self.remove_button.clicked.connect(self.remove_folder)
        self.layout.addWidget(self.remove_button)

        self.upload_button = QPushButton("Upload Now")
        self.upload_button.clicked.connect(self.upload_folders)
        self.layout.addWidget(self.upload_button)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.layout.addWidget(self.progress_bar)

        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.layout.addWidget(self.log)

        self.drive_sync = DriveSync(self.update_log)
        self.sync_thread = None
        self.load_config()

    def load_config(self):
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, 'r') as f:
                folders = json.load(f).get('folders', [])
            for folder in folders:
                self.folder_list.addItem(folder)
        self.start_sync()

    def save_config(self):
        folders = [self.folder_list.item(i).text() for i in range(self.folder_list.count())]
        with open(CONFIG_FILE, 'w') as f:
            json.dump({'folders': folders}, f)

    def add_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Folder")
        if folder and folder not in [self.folder_list.item(i).text() for i in range(self.folder_list.count())]:
            self.folder_list.addItem(folder)
            self.save_config()
            if self.sync_thread and self.sync_thread.isRunning():
                self.sync_thread.stop()
            self.start_sync()

    def remove_folder(self):
        selected = self.folder_list.currentItem()
        if selected:
            self.folder_list.takeItem(self.folder_list.row(selected))
            self.save_config()
            if self.sync_thread and self.sync_thread.isRunning():
                self.sync_thread.stop()
            self.start_sync()

    def upload_folders(self):
        folders = [self.folder_list.item(i).text() for i in range(self.folder_list.count())]
        if not folders:
            self.log.append("No folders selected to upload!")
            return
        self.log.append("Loading: Uploading folders...")
        self.progress_bar.setValue(0)
        for folder in folders:
            folder_name = os.path.basename(folder)
            messages = self.drive_sync.upload_all_files(
                folder, 
                folder_name, 
                lambda p: self.progress_bar.setValue(p)
            )
            for msg in messages:
                self.log.append(msg)
        self.log.append("Upload complete")
        self.progress_bar.setValue(100)

    def start_sync(self):
        folders = [self.folder_list.item(i).text() for i in range(self.folder_list.count())]
        if not folders:
            self.log.append("No folders selected. Add a folder to start syncing.")
            return
        if self.sync_thread and self.sync_thread.isRunning():
            self.sync_thread.stop()
        self.sync_thread = SyncThread(folders, self.drive_sync)
        self.sync_thread.log_signal.connect(self.update_log)
        self.sync_thread.progress_signal.connect(self.update_progress)
        self.sync_thread.start()

    def update_log(self, message):
        self.log.append(message)

    def update_progress(self, value):
        self.progress_bar.setValue(value)

    def closeEvent(self, event):
        if self.sync_thread and self.sync_thread.isRunning():
            self.sync_thread.stop()
        event.accept()

if __name__ == '__main__':
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())