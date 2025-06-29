#!/usr/bin/env python3
"""
Cloudflare Images Migration Tool

A tool to migrate all images in a codebase to Cloudflare Images,
replacing local and external image references with Cloudflare URLs.
"""

import click
import sys
import os
import time
from pathlib import Path

# Add the current directory to the Python path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.config import Config
from src.logger import setup_logger
from src.migrator import ImageMigrator
from src.utils import validate_path


@click.command()
@click.argument('source_path', type=click.Path(exists=True))
@click.option('--account-id', help='Cloudflare Account ID')
@click.option('--api-token', help='Cloudflare API Token')
@click.option('--output-dir', help='Output directory (default: creates backup of source)')
@click.option('--dry-run', is_flag=True, help='Preview changes without making them')
@click.option('--backup/--no-backup', default=True, help='Create backup before modifying files')
@click.option('--config-file', help='Path to configuration file')
@click.option('--verbose', '-v', is_flag=True, help='Enable verbose logging')
@click.option('--file-types', help='Comma-separated list of file extensions to process')
@click.option('--exclude-dirs', help='Comma-separated list of directories to exclude')
@click.option('--security-level', type=click.Choice(['standard', 'enterprise']), default='enterprise', 
              help='Security validation level')
@click.option('--generate-security-report', is_flag=True, help='Generate enterprise security report')
@click.option('--optimization-level', type=click.Choice(['conservative', 'balanced', 'aggressive']), 
              default='balanced', help='Image optimization level')
@click.option('--export-csv', help='Export image tracking data to CSV file')
@click.option('--show-stats', is_flag=True, help='Show comprehensive upload statistics')
def main(source_path, account_id, api_token, output_dir, dry_run, backup, 
         config_file, verbose, file_types, exclude_dirs, security_level, 
         generate_security_report, optimization_level, export_csv, show_stats):
    """
    Migrate all images in a codebase to Cloudflare Images with enterprise-grade security.
    
    SOURCE_PATH can be a directory or a zip file containing the codebase.
    
    🔒 ENTERPRISE FEATURES:
    • Advanced security validation with threat detection
    • Premium image quality optimization 
    • Comprehensive audit logging and compliance
    • Real-time monitoring and reporting
    • SOX, GDPR, HIPAA, PCI DSS compliance support
    """
    
    # Setup logging
    logger = setup_logger(verbose)
    
    try:
        # Load configuration
        config = Config(
            config_file=config_file,
            account_id=account_id,
            api_token=api_token,
            output_dir=output_dir,
            dry_run=dry_run,
            backup=backup,
            file_types=file_types,
            exclude_dirs=exclude_dirs,
            security_level=security_level,
            optimization_level=optimization_level
        )
        
        # Validate configuration
        if not config.validate():
            logger.error("Configuration validation failed. Please check your settings.")
            sys.exit(1)
        
        # Initialize migrator
        migrator = ImageMigrator(config, logger)
        
        # Validate source path
        source_path = validate_path(source_path)
        
        # Run migration
        success = migrator.migrate(source_path)
        
        # Generate security report if requested
        if generate_security_report and success:
            logger.info("Generating enterprise security report...")
            try:
                security_report = migrator.cf_client.generate_security_report()
                report_path = Path(f"security_report_{int(time.time())}.json")
                
                with open(report_path, 'w') as f:
                    import json
                    json.dump(security_report, f, indent=2, default=str)
                
                logger.info(f"✓ Security report generated: {report_path}")
                logger.info(f"Security Level: {security_report.get('security_level', 'UNKNOWN')}")
                logger.info(f"Compliance Status: {security_report.get('compliance_status', 'UNKNOWN')}")
                
            except Exception as e:
                logger.error(f"Failed to generate security report: {str(e)}")
        
        if success:
            logger.info("Migration completed successfully!")
            
            # Show comprehensive statistics
            stats = migrator.cf_client.get_upload_stats()
            
            if show_stats or security_level == 'enterprise':
                logger.info("📊 Comprehensive Upload Statistics:")
                logger.info(f"  • Current session: {stats.get('current_session_images', 0)} images")
                logger.info(f"  • Total images ever: {stats.get('total_images_ever', 0)}")
                logger.info(f"  • Total sessions: {stats.get('total_sessions', 0)}")
                logger.info(f"  • Total size: {stats.get('total_size_mb', 0):.2f} MB")
                logger.info(f"  • Recent uploads (24h): {stats.get('recent_uploads_24h', 0)}")
                
                if security_level == 'enterprise':
                    logger.info("🔒 Enterprise Security Summary:")
                    if 'security_validations' in stats:
                        logger.info(f"  • Security validations: {stats['security_validations']}")
                    if 'security_blocks' in stats:
                        logger.info(f"  • Security blocks: {stats['security_blocks']}")
                    if 'optimizations_applied' in stats:
                        logger.info(f"  • Quality optimizations: {stats['optimizations_applied']}")
                    if 'size_savings_mb' in stats:
                        logger.info(f"  • Size savings: {stats['size_savings_mb']:.2f} MB")
            
            # Export to CSV if requested
            if export_csv:
                logger.info(f"Exporting tracking data to CSV: {export_csv}")
                if migrator.cf_client.export_tracking_data(export_csv, include_session_only=False):
                    logger.info(f"✓ Successfully exported tracking data to {export_csv}")
                else:
                    logger.error(f"✗ Failed to export tracking data to {export_csv}")
            
            sys.exit(0)
        else:
            logger.error("Migration failed. Check logs for details.")
            sys.exit(1)
            
    except KeyboardInterrupt:
        logger.info("Migration interrupted by user.")
        sys.exit(1)
    except Exception as e:
        logger.error(f"Unexpected error: {str(e)}")
        if verbose:
            import traceback
            traceback.print_exc()
        sys.exit(1)


if __name__ == '__main__':
    main() 