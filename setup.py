#!/usr/bin/env python3
"""
Setup script for Cloudflare Images Migration Tool
Enterprise-grade image migration with persistent tracking and duplicate detection
"""

import os
import sys
from pathlib import Path


def create_env_template():
    """Create .env template file."""
    env_content = """# Cloudflare Images Migration Tool - Environment Variables
# Add your actual credentials below

# Required: Your Cloudflare credentials
CLOUDFLARE_ACCOUNT_ID=your_cloudflare_account_id_here
CLOUDFLARE_API_TOKEN=your_cloudflare_api_token_here

# Alternative names (also supported)
# CF_ACCOUNT_ID=your_cloudflare_account_id_here
# CF_API_TOKEN=your_cloudflare_api_token_here
"""
    
    env_file = Path(".env.template")
    env_file.write_text(env_content)
    print(f"✓ Created {env_file}")
    print("  Copy this to .env and add your credentials")


def create_config_template():
    """Create config.yaml template if it doesn't exist."""
    config_file = Path("config.yaml")
    example_file = Path("config.yaml.example")
    
    if not config_file.exists() and example_file.exists():
        import shutil
        shutil.copy2(example_file, config_file)
        print(f"✓ Created {config_file} from template")
        print("  Edit this file with your Cloudflare credentials")
    elif config_file.exists():
        print(f"! {config_file} already exists")
    else:
        print(f"! Could not find {example_file}")


def initialize_tracking_database():
    """Initialize the tracking database."""
    print("Initializing tracking database...")
    
    try:
        # Import the ImageTracker to initialize the database
        sys.path.insert(0, 'src')
        from image_tracker import ImageTracker
        
        tracker = ImageTracker()
        print(f"✓ Tracking database initialized: {tracker.db_path}")
        print("  This database will track all your migrations and prevent duplicates")
        return True
    except Exception as e:
        print(f"✗ Error initializing tracking database: {e}")
        return False


def install_dependencies():
    """Install required dependencies."""
    print("Installing dependencies...")
    
    try:
        import subprocess
        result = subprocess.run([sys.executable, "-m", "pip", "install", "-r", "requirements.txt"], 
                              capture_output=True, text=True)
        
        if result.returncode == 0:
            print("✓ Dependencies installed successfully")
            return True
        else:
            print(f"✗ Failed to install dependencies: {result.stderr}")
            return False
    except Exception as e:
        print(f"✗ Error installing dependencies: {e}")
        return False


def run_tests():
    """Run the test script."""
    print("Running setup tests...")
    
    try:
        import subprocess
        result = subprocess.run([sys.executable, "test_setup.py"], 
                              capture_output=False)
        return result.returncode == 0
    except Exception as e:
        print(f"✗ Error running tests: {e}")
        return False


def display_feature_summary():
    """Display a summary of enterprise features."""
    print("\n🔒 Enterprise Features Enabled:")
    print("   • Advanced threat detection and security scanning")
    print("   • AI-powered image optimization and quality enhancement")
    print("   • Persistent duplicate detection across sessions")
    print("   • Comprehensive tracking database with full metadata")
    print("   • CSV export for analytics and reporting")
    print("   • Enhanced image detection (badges, GitHub assets, CDN images)")
    print("   • SOX, GDPR, HIPAA, PCI DSS compliance support")
    print("   • Real-time statistics and performance monitoring")


def main():
    """Main setup function."""
    print("Cloudflare Images Migration Tool - Enterprise Setup")
    print("=" * 55)
    print("Setting up enterprise-grade image migration with tracking...")
    
    # Check if we're in the right directory
    if not Path("main.py").exists():
        print("✗ Please run this from the project root directory")
        return 1
    
    print("\n1. Installing dependencies...")
    if not install_dependencies():
        print("Setup failed at dependency installation")
        return 1
    
    print("\n2. Creating configuration templates...")
    create_env_template()
    create_config_template()
    
    print("\n3. Initializing tracking database...")
    initialize_tracking_database()
    
    print("\n4. Running setup tests...")
    if run_tests():
        display_feature_summary()
        print("\n🎉 Enterprise setup completed successfully!")
        print("\nNext steps:")
        print("1. Add your Cloudflare credentials to .env or config.yaml")
        print("2. Test with: python main.py --help")
        print("3. View statistics: python main.py --show-stats")
        print("4. Try a dry run: python main.py /path/to/project --dry-run --verbose")
        print("5. Run migration: python main.py /path/to/project --show-stats")
        print("\n📊 Tracking database: cloudflare_images.db")
        print("   This database will track all migrations and prevent duplicate uploads")
    else:
        print("\n⚠️  Setup completed with some test failures")
        print("Check the test output above for details")
    
    return 0


if __name__ == "__main__":
    sys.exit(main()) 