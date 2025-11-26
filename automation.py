import os.path
import json
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from datetime import datetime

# --- SETTINGS ---
TARGET_FOLDER_ID = '' # Enter folder target ID here

# Where the 'Changelog' doc is located.
#    (Defaulting to the same folder)
CHANGELOG_LOCATION_ID = '' #Enter ID of google doc that acts as changelog here
CHANGELOG_DOC_NAME = 'Changelog'
# ^^^^^^^^^^^^^^  END OF SETTINGS  ^^^^^^^^^^^^^^^^^^

# ---CONSTANTS ---
SCOPES = [
    'https://www.googleapis.com/auth/drive',
    'https://www.googleapis.com/auth/documents'
]
CREDENTIALS_FILE = 'credentials.json'
TOKEN_FILE = 'token.json'
#snapshot of the folder's tree structure
STATE_FILE = 'tree_state.json' 

def authenticate():
    """Handles user authentication via OAuth 2.0.
    Creates or refreshes 'token.json'.
    """
    creds = None
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
    
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception as e:
                print(f"Error refreshing token: {e}")
                print("Please re-authenticate.")
                if os.path.exists(TOKEN_FILE):
                    os.remove(TOKEN_FILE)
                return authenticate() 
        else:
            if not os.path.exists(CREDENTIALS_FILE):
                print(f"Error: '{CREDENTIALS_FILE}' not found.")
                print("Please download your credentials JSON from Google Cloud Console")
                print("and rename it to 'credentials.json' in this directory.")
                return None
            flow = InstalledAppFlow.from_client_secrets_file(
                CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        
        with open(TOKEN_FILE, 'w') as token:
            token.write(creds.to_json())
            
    return creds

def get_drive_id_for_folder(drive_service, folder_id):
    """Finds the Shared Drive ID for a given folder, if it exists."""
    try:
        file_meta = drive_service.files().get(
            fileId=folder_id,
            supportsAllDrives=True,
            fields='driveId'
        ).execute()
        return file_meta.get('driveId')
        
    except HttpError as error:
        print(f"An error occurred getting folder metadata: {error}")
        return None

def get_shared_drive_query_params(drive_id, fields):
    """Helper to create the correct API params for Shared Drive vs. My Drive."""
    if drive_id:
        # We are in a Shared Drive
        return {
            'driveId': drive_id,
            'corpora': 'drive',
            'supportsAllDrives': True,
            'includeItemsFromAllDrives': True,
            'fields': fields
        }
    else:
        # We are in 'My Drive'
        return {
            'corpora': 'user',
            'supportsAllDrives': True, 
            'fields': fields
        }

def get_folder_structure(drive_service, folder_id, drive_id):
    """
    Recursively fetches the folder structure.
    Returns a list of strings representing the tree.
    """
    print("Building recursive folder tree (with owners)...")
    index_lines = []
    
    def get_owner_name(item):
        """Helper to safely extract the owner's display name."""
        owners = item.get('owners')
        if owners and len(owners) > 0:
            return owners[0].get('displayName', 'Unknown Owner')
        if not owners:
            modifier = item.get('lastModifyingUser')
            if modifier:
                return modifier.get('displayName', 'Unknown Owner')
        return 'Unknown Owner'

    def list_folders_recursive(parent_id, indent_level):
        indent = "  " * indent_level 
        list_fields = "files(id, name, owners(displayName), lastModifyingUser(displayName))"
        query_params = get_shared_drive_query_params(drive_id, list_fields)

        # Query for files first
        try:
            file_query = (
                f"'{parent_id}' in parents and "
                f"mimeType != 'application/vnd.google-apps.folder' and "
                f"trashed = false"
            )
            file_results = drive_service.files().list(
                q=file_query,
                orderBy='name',
                **query_params
            ).execute()
            for file in file_results.get('files', []):
                owner = get_owner_name(file)
                index_lines.append(f"{indent}* {file['name']} (Owner: {owner})") 
        except HttpError as error:
            print(f"An error occurred listing files in {parent_id}: {error}")

        # Query for folders next
        try:
            folder_query = (
                f"'{parent_id}' in parents and "
                f"mimeType = 'application/vnd.google-apps.folder' and "
                f"trashed = false"
            )
            folder_results = drive_service.files().list(
                q=folder_query,
                orderBy='name',
                **query_params
            ).execute()
            for folder in folder_results.get('files', []):
                owner = get_owner_name(folder)
                index_lines.append(f"{indent}- {folder['name']} (Owner: {owner})")
                list_folders_recursive(folder['id'], indent_level + 1)
        except HttpError as error:
            print(f"An error occurred listing folders in {parent_id}: {error}")

    # Start the recursion from the target folder
    try:
        root_folder = drive_service.files().get(
            fileId=folder_id, 
            supportsAllDrives=True, 
            fields='name, owners(displayName), lastModifyingUser(displayName)'
        ).execute()
        owner = get_owner_name(root_folder)
        index_lines.append(f"- {root_folder['name']} (Root) (Owner: {owner})")
        list_folders_recursive(folder_id, 1) 
    except HttpError as error:
        print(f"An error occurred getting root folder {folder_id}: {error}")
        return [] 

    print("...Folder tree built.")
    return index_lines


def find_or_create_changelog(drive_service, docs_service, parent_folder_id, drive_id):
    """Finds the 'Changelog' doc in parent_folder_id. If not found, creates it."""
    print(f"Looking for '{CHANGELOG_DOC_NAME}' document...")
    try:
        query = (
            f"name = '{CHANGELOG_DOC_NAME}' and "
            f"mimeType = 'application/vnd.google-apps.document' and "
            f"'{parent_folder_id}' in parents and trashed = false"
        )
        query_params = get_shared_drive_query_params(drive_id, "files(id, name)")
        response = drive_service.files().list(q=query, **query_params).execute()
        files = response.get('files', [])
        
        if files:
            doc_id = files[0]['id']
            print(f"...Found. Document ID: {doc_id}")
            return doc_id
        else:
            print(f"...'{CHANGELOG_DOC_NAME}' not found. Creating it...")
            file_metadata = {
                'name': CHANGELOG_DOC_NAME,
                'mimeType': 'application/vnd.google-apps.document',
                'parents': [parent_folder_id] 
            }
            create_params = {'body': file_metadata}
            if drive_id:
                create_params['supportsAllDrives'] = True
                
            file = drive_service.files().create(**create_params).execute()
            doc_id = file.get('id')
            print(f"...Created. Document ID: {doc_id}")
            
            try:
                requests = [{'insertText': {'location': {'index': 1}, 'text': f"{CHANGELOG_DOC_NAME}\n"}}]
                docs_service.documents().batchUpdate(
                    documentId=doc_id, 
                    body={'requests': requests}
                ).execute()
            except Exception:
                pass 
            return doc_id
    except HttpError as error:
        print(f"An error occurred finding or creating the doc: {error}")
        return None

# --- *** MODIFIED FUNCTION *** ---

def prepend_to_changelog(docs_service, doc_id, new_changes_content):
    """
    Prepends the new change content to the top of the Google Doc
    and makes the timestamp line bold.
    """
    
    if not new_changes_content:
        print("No new content to prepend to changelog.")
        return

    print(f"Prepending new entries to '{CHANGELOG_DOC_NAME}'...")
    
    timestamp = datetime.now().strftime('%Y-%m-%d %I:%M %p %Z')
    
    # We create the log entry line separately to get its length
    log_entry_line = f"--- Log Entry: {timestamp} ---\n"
    rest_of_content = f"{new_changes_content}\n\n"
    
    content_to_add = log_entry_line + rest_of_content

    try:
        # We send two requests in one batch:
        # 1. Insert all the text at the beginning (index 1).
        # 2. Update the style of just the log entry line to be bold.
        requests = [
            {
                'insertText': {
                    'location': { 'index': 1 },
                    'text': content_to_add
                }
            },
            {
                'updateTextStyle': {
                    'range': {
                        'startIndex': 1,
                        'endIndex': 1 + len(log_entry_line) # Range covers just the log line
                    },
                    'textStyle': {
                        'bold': True
                    },
                    'fields': 'bold' # Tell the API we are *only* updating the bold property
                }
            }
        ]
        
        body = {'requests': requests}
        docs_service.documents().batchUpdate(documentId=doc_id, body=body).execute()
        
        print(f"...Successfully prepended to '{CHANGELOG_DOC_NAME}'.")

    except HttpError as error:
        print(f"An error occurred updating the doc: {error}")
    except Exception as e:
        print(f"An unexpected error occurred: {e}")

# --- State Management Functions ---

def load_previous_state(state_file):
    """Loads the saved folder tree (a list of strings) from a JSON file."""
    if not os.path.exists(state_file):
        print("No previous state file found. Will log all items as new.")
        return [] 
    try:
        with open(state_file, 'r') as f:
            state = json.load(f)
            if isinstance(state, list):
                print(f"Successfully loaded {len(state)} lines from previous state.")
                return state
            else:
                print("Error: State file is in an invalid format. Ignoring old state.")
                return []
    except json.JSONDecodeError:
        print("Error decoding state file. Ignoring old state.")
        return []
    except Exception as e:
        print(f"Error loading state file: {e}. Ignoring old state.")
        return []

def save_current_state(state_file, current_tree_lines):
    """Saves the current folder tree (a list of strings) to a JSON file."""
    print(f"Saving current folder state ({len(current_tree_lines)} lines) to {state_file}...")
    try:
        with open(state_file, 'w') as f:
            json.dump(current_tree_lines, f, indent=2)
        print("...State saved.")
    except Exception as e:
        print(f"Error saving state file: {e}")

# --- Comparison Functions ---

def find_additions_with_context(old_lines, new_lines):
    """
    Compares the old and new tree.
    Returns a list of strings, where each new item is prepended
    by its parent structure.
    """
    print("Comparing state to find additions...")
    old_lines_set = set(old_lines)
    
    new_item_indices = []
    for i, line in enumerate(new_lines):
        if line not in old_lines_set:
            new_item_indices.append(i)

    if not new_item_indices:
        return [] # No changes
        
    print(f"Found {len(new_item_indices)} new items to process.")

    final_changelog_output = []
    logged_lines_set = set()

    for index in new_item_indices:
        new_item_line = new_lines[index]
        new_item_indent = len(new_item_line) - len(new_item_line.lstrip(' '))
        
        path_for_this_item = []
        current_indent_to_find = new_item_indent

        for j in range(index - 1, -1, -1):
            potential_parent_line = new_lines[j]
            potential_parent_indent = len(potential_parent_line) - len(potential_parent_line.lstrip(' '))
            
            if potential_parent_indent < current_indent_to_find:
                path_for_this_item.append(potential_parent_line)
                current_indent_to_find = potential_parent_indent
                
                if potential_parent_indent == 0:
                    break
        
        path_for_this_item.reverse()
        
        for parent_line in path_for_this_item:
            if parent_line not in logged_lines_set:
                final_changelog_output.append(parent_line)
                logged_lines_set.add(parent_line)
        
        if new_item_line not in logged_lines_set:
            final_changelog_output.append(new_item_line)
            logged_lines_set.add(new_item_line)
            
    return final_changelog_output

def find_deletions(old_lines, new_lines):
    """
    Finds all lines from old_lines that are not in new_lines.
    Returns a list of strings, preserving the tree structure.
    """
    print("Comparing state to find deletions...")
    new_lines_set = set(new_lines)
    deleted_items_output = []
    
    for line in old_lines:
        if line not in new_lines_set:
            deleted_items_output.append(line)
    
    if deleted_items_output:
        print(f"Found {len(deleted_items_output)} deleted items.")
    
    return deleted_items_output

# --- Main Function ---

def main():
    """Main function to run the changelog generator."""
    print("--- Google Drive Folder Changelog ---")
    
    if TARGET_FOLDER_ID == 'PASTE_YOUR_FOLDER_ID_HERE':
        print("Error: Please edit the script and set 'TARGET_FOLDER_ID' at the top.")
        return

    # 1. Authenticate and build services
    creds = authenticate()
    if not creds:
        return
        
    try:
        drive_service = build('drive', 'v3', credentials=creds)
        docs_service = build('docs', 'v1', credentials=creds)
    except Exception as e:
        print(f"Error building API services: {e}")
        return

    # 2. Automatically determine if this is in a Shared Drive
    shared_drive_id = get_drive_id_for_folder(drive_service, TARGET_FOLDER_ID)
    if shared_drive_id:
        print(f"Folder is in Shared Drive: {shared_drive_id}")
    else:
        print("Folder is in 'My Drive'.")
    
    # 3. Load the previous folder tree state
    old_tree_lines = load_previous_state(STATE_FILE)

    # 4. Get the current folder tree state (with owners)
    current_tree_lines = get_folder_structure(drive_service, TARGET_FOLDER_ID, shared_drive_id)
    
    if not current_tree_lines:
         print("Error: Could not generate folder tree. Exiting.")
         return

    # 5. Compare states to find BOTH additions and deletions
    additions_list = find_additions_with_context(old_tree_lines, current_tree_lines)
    deletions_list = find_deletions(old_tree_lines, current_tree_lines)
    
    if not additions_list and not deletions_list:
        print("No changes detected in folder structure.")
    else:
        print("Changes detected. Building log content...")
        changelog_parts = []
        
        # Add additions to the log
        if additions_list:
            changelog_parts.append("--- Items Added ---")
            changelog_parts.extend(additions_list)
        
        # Add deletions to the log
        if deletions_list:
            if additions_list: # Add spacing if both are present
                changelog_parts.append("\n--- Items Deleted ---")
            else:
                changelog_parts.append("--- Items Deleted ---")
            changelog_parts.extend(deletions_list)

        # 6. Find (or create) the changelog doc
        changelog_id = find_or_create_changelog(drive_service, docs_service, CHANGELOG_LOCATION_ID, shared_drive_id)
        if not changelog_id:
            return
            
        # 7. Prepend the new, structured content to the changelog doc
        new_changes_content = "\n".join(changelog_parts)
        prepend_to_changelog(docs_service, changelog_id, new_changes_content)

    # 8. Save the new state as the "previous" state for next run
    save_current_state(STATE_FILE, current_tree_lines)
    
    print("\n--- Process Complete ---")

if __name__ == '__main__':
    main()
