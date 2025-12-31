from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
import os

# Define the scope (full access to Google Drive)
SCOPES = ['https://www.googleapis.com/auth/drive']

# Path to your credentials file
CREDENTIALS_FILE = 'google_drive_cred.json'

def authenticate():
    creds = None
    # Check if token.json exists (stores access token after first run)
    if os.path.exists('token.json'):
        creds = Credentials.from_authorized_user_file('token.json', SCOPES)
    # If no valid credentials, prompt user to log in
    if not creds or not creds.valid:
        flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
        creds = flow.run_local_server(port=0)
        # Save the credentials for next run
        with open('token.json', 'w') as token:
            token.write(creds.to_json())
    return build('drive', 'v3', credentials=creds)

def list_files(service):
    # List the first 10 files in Google Drive
    results = service.files().list(pageSize=10, fields="files(id, name)").execute()
    files = results.get('files', [])
    if not files:
        print("No files found.")
    else:
        print("Files:")
        for file in files:
            print(f"{file['name']} ({file['id']})")

if __name__ == '__main__':
    service = authenticate()
    list_files(service)