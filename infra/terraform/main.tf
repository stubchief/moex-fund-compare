terraform {
  required_providers {
    yandex = {
      source  = "yandex-cloud/yandex"
      version = "~> 0.130"
    }
  }

  backend "s3" {
    endpoints = {
      s3 = "https://storage.yandexcloud.net"
    }
    bucket                      = "moex-fund-compare-tfstate"
    key                         = "terraform.tfstate"
    region                      = "ru-central1"

    skip_region_validation      = true
    skip_credentials_validation = true
    skip_requesting_account_id  = true
    skip_s3_checksum            = true
  }
}

provider "yandex" {
  service_account_key_file = "${path.module}/key.json"
  folder_id                = var.folder_id
  zone                     = var.zone
}

# -----------------------------------------------------------------------
# Network
# -----------------------------------------------------------------------

resource "yandex_vpc_network" "etf_network" {
  name = "${var.vm_name}-network"
}

resource "yandex_vpc_subnet" "etf_subnet" {
  name           = "${var.vm_name}-subnet"
  zone           = var.zone
  network_id     = yandex_vpc_network.etf_network.id
  v4_cidr_blocks = ["10.0.1.0/24"]
}

# -----------------------------------------------------------------------
# Security group
# -----------------------------------------------------------------------

resource "yandex_vpc_security_group" "etf_sg" {
  name       = "${var.vm_name}-sg"
  network_id = yandex_vpc_network.etf_network.id

  # SSH. GitHub-hosted runners have no fixed IPs, so the default stays open;
  # key-based auth only. Narrow it with ssh_allowed_cidrs if you deploy from elsewhere.
  dynamic "ingress" {
    for_each = var.ssh_allowed_cidrs
    content {
      protocol       = "TCP"
      description    = "SSH"
      port           = 22
      v4_cidr_blocks = [ingress.value]
    }
  }

  ingress {
    protocol       = "TCP"
    description    = "FastAPI dashboard"
    port           = 8000
    v4_cidr_blocks = ["0.0.0.0/0"]
  }

  # The Airflow UI is NOT public by default (no rule at all): use an SSH tunnel,
  #   ssh -L 8080:localhost:8080 ubuntu@<vm_external_ip>
  # or list trusted CIDRs in airflow_allowed_cidrs.
  dynamic "ingress" {
    for_each = var.airflow_allowed_cidrs
    content {
      protocol       = "TCP"
      description    = "Airflow UI"
      port           = 8080
      v4_cidr_blocks = [ingress.value]
    }
  }

  egress {
    protocol       = "ANY"
    description    = "Allow all outbound"
    v4_cidr_blocks = ["0.0.0.0/0"]
  }
}

# -----------------------------------------------------------------------
# Compute instance
# -----------------------------------------------------------------------

data "yandex_compute_image" "ubuntu" {
  family = var.image_family
}

resource "yandex_compute_instance" "etf_vm" {
  name        = var.vm_name
  platform_id = var.platform_id
  zone        = var.zone

  resources {
    cores  = var.cores
    memory = var.memory
  }

  boot_disk {
    initialize_params {
      image_id = data.yandex_compute_image.ubuntu.id
      size     = var.disk_size
      type     = "network-hdd"
    }
  }

  network_interface {
    subnet_id          = yandex_vpc_subnet.etf_subnet.id
    nat                = true
    security_group_ids = [yandex_vpc_security_group.etf_sg.id]
  }

  metadata = {
    ssh-keys = "ubuntu:${file(var.ssh_public_key_path)}"
    user-data = templatefile("${path.module}/cloud-init.yaml.tftpl", {
      postgres_user          = var.postgres_user
      postgres_password      = var.postgres_password
      postgres_db            = var.postgres_db
      airflow_admin_user     = var.airflow_admin_user
      airflow_admin_password = var.airflow_admin_password
      repo_url               = var.repo_url
    })
  }

  lifecycle {
    # `image_family` always resolves to the newest image. Without this, the next
    # `terraform apply` would plan to REPLACE the VM (and with it the Postgres
    # volume) as soon as a new Ubuntu image appears.
    ignore_changes = [boot_disk[0].initialize_params[0].image_id]

    # Postgres data lives on this VM: refuse to destroy it by accident.
    # To tear the project down on purpose, remove this line first.
    prevent_destroy = true
  }
}

# -----------------------------------------------------------------------
# Outputs
# -----------------------------------------------------------------------

output "vm_external_ip" {
  description = "Public IP - use this for SSH and as the GitHub Actions deploy target"
  value       = yandex_compute_instance.etf_vm.network_interface[0].nat_ip_address
}

output "ssh_command" {
  value = "ssh ubuntu@${yandex_compute_instance.etf_vm.network_interface[0].nat_ip_address}"
}